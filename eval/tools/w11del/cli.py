"""``python -m w11del <verb>``: the OI-1148 card's tools.

    snapshot         read an act's scope BEFORE it runs (ids, counts and hashes to <out>/; file manifests and the
                     vector sample to <out>/local-only/). READ ONLY. Exit 2 when a given document is not in the store
                     or an exposure the leg requires is missing (no act follows such a snapshot).
    check            read the store AFTER the act and print the card's verdict for one leg and phase. READ ONLY.
    plant-check      on a CLONE after the product's own act: plant each generic known-bad arm on that end state,
                     read it with the leg's checks, roll everything back. Exit 0 = every arm printed FAIL as
                     declared. Refused on any database that is not a lane or clone one.
    proof            the card's sensitivity proof: its synthetic store seeded COMMITTED on a LANE database, removed by
                     the product's own removal core, read, planted, and removed again (the database is proven back at
                     its baseline). Refused on any database that is not a lane one or that holds a document.
    list-checks      the card's checks list for the two expected-schema files (no database).
    census           the card's table rows against the two expected-schema files (no database); --strict exits 1
                     when a table is unlisted or its card row is a stub.
    contract-status  which contract values are still stubs (no database).

EXIT CODES of ``check``: 0 PASS, 1 FAIL, 2 NO READING, 3 REFUSED or REHEARSAL (not a reading: a wrong database, a
phase the leg is not read at, ``--allow-contract-stubs``), 4 TOOL FAULT (an exception: its class is printed, never
its message, which can carry ids). A run order reads the VERDICT line as well as the code.

The database is the one KM_DATABASE_URL names (never an argument, never printed); ``--expect-db`` must equal
``current_database()`` or the verb refuses before any other statement (TST.01; MIG.13). No verb calls a model.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from w11del.catalogue import census, render_list
from w11del.checks import Ctx, run_checks
from w11del.expect import (
    PHASES,
    load_contract,
    load_expectations,
    load_legs,
    load_product_registry,
)
from w11del.model import (
    EXIT,
    EXIT_REFUSED,
    EXIT_TOOL_FAULT,
    VERDICT_PASS,
    VERDICT_REHEARSAL,
    decide,
    render,
)
from w11del.onstore import plant_and_check
from w11del.proof import ALLOWED_DB, run_proof
from w11del.snapshot import take_full_snapshot

REPO = Path(__file__).resolve().parents[3]
EXPECTED_SCHEMAS = {
    "shared": REPO / "migrations" / "expected-schema.txt",
    "personal": REPO / "migrations" / "expected-schema-personal.txt",
}
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def expected_tables(path: Path) -> list[str]:
    """The tables an expected-schema file lists (its TBL lines)."""
    return sorted(
        ln.split()[1]
        for ln in path.read_text(encoding="utf-8").splitlines()
        if ln.startswith("TBL ")
    )


def _engine() -> Engine:
    from km.common.db import make_engine

    return make_engine()


def _open(engine: Engine, expect_db: str, *, read_only: bool, timeout_s: int) -> Connection:
    conn = engine.connect()
    got = str(conn.execute(text("SELECT current_database()")).scalar_one())
    if got != expect_db:
        conn.close()
        raise SystemExit(f"w11del: refused: connected to {got!r}, --expect-db says {expect_db!r}")
    conn.rollback()
    conn.begin()
    if read_only:
        # one snapshot of the store for every statement of the run (REPEATABLE READ), and no write possible
        conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    conn.execute(text(f"SET LOCAL statement_timeout = '{int(timeout_s)}s'"))
    return conn


def _toml(path: str) -> Mapping[str, Any]:
    return tomllib.loads(Path(path).read_text(encoding="utf-8"))


def _doc_ids(args: argparse.Namespace) -> list[str]:
    ids = list(args.doc_id or [])
    if args.doc_ids_file:
        ids += [ln.strip() for ln in Path(args.doc_ids_file).read_text().splitlines() if ln.strip()]
    if not ids:
        raise SystemExit("w11del snapshot: refused: no document id given")
    return ids


def cmd_snapshot(args: argparse.Namespace) -> int:
    legs = load_legs()
    leg = legs[args.leg]
    out = Path(args.out).resolve()
    if (out / "snapshot.json").exists():
        raise SystemExit(
            f"w11del snapshot: refused: {out}/snapshot.json exists (a snapshot is never overwritten)"
        )
    exp, contract = load_expectations(), load_contract(Path(args.contract))
    doc_ids = _doc_ids(args)
    conn = _open(_engine(), args.expect_db, read_only=True, timeout_s=args.timeout_s)
    try:
        if args.store_id:
            conn.execute(text("SELECT set_config('km.store', :s, true)"), {"s": args.store_id})
        snap, files, vectors = take_full_snapshot(
            conn,
            doc_ids,
            leg=leg,
            exp=exp,
            contract=contract,
            toml=_toml(args.km_toml),
            store_id=args.store_id,
            held_doc_ids=list(args.held_doc_id or []),
            source_roots=[Path(p) for p in args.source_root or []],
            raw_root=Path(args.raw_root) if args.raw_root else None,
            derived_root=Path(args.derived_root) if args.derived_root else None,
            n_vectors=int(args.vectors),
            hash_sources=bool(args.hash_sources),
        )
    finally:
        conn.rollback()
        conn.close()
    (out / "local-only").mkdir(parents=True, exist_ok=True)
    (out / "snapshot.json").write_text(json.dumps(snap, sort_keys=True), encoding="utf-8")
    (out / "local-only" / "files-before.json").write_text(
        json.dumps(files, sort_keys=True), encoding="utf-8"
    )
    (out / "local-only" / "vectors.json").write_text(json.dumps(vectors), encoding="utf-8")
    print(f"SNAPSHOT leg={leg.name} act={leg.act} policy={leg.policy} db={snap['db']}")
    exposure = snap["exposure"]
    for k, v in sorted(exposure.items()):
        print(f"EXPOSURE {k}={v}")
    floor = snap["floor"]
    print(
        f"FLOOR lever={floor['lever']} applies_to={floor['applies_to']} min_visible_facts={floor['min_visible_facts']}"
    )
    missing = [k for k in leg.require_exposure if int(exposure.get(k, 0)) < 1]
    found, given = int(exposure["docs"]), len(set(doc_ids)) + len(snap["children"])
    print(
        f"SNAPSHOT-FIT required={len(leg.require_exposure)} missing={len(missing)} :: {','.join(missing) or '-'}"
    )
    print(f"SNAPSHOT-DOCS given={len(set(doc_ids))} with_children={given} found={found}")
    ok = not missing and found == given
    print(f"SNAPSHOT-VERDICT {'READABLE' if ok else 'NOT-READABLE: no act follows this snapshot'}")
    return 0 if ok else 2


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, *_a: Any, **_k: Any
    ) -> None:  # a redirect would carry the cookie elsewhere
        return None


def _fetcher(api_base: str | None, cookie_file: str | None):
    if not api_base:
        return None
    parts = urlsplit(api_base)
    if parts.scheme != "http" or parts.hostname not in LOOPBACK_HOSTS:
        raise SystemExit(
            "w11del check: refused: --api-base must be http on a loopback host (the store's own API; INV.06)"
        )
    cookie = Path(cookie_file).read_text().strip() if cookie_file else ""
    opener = urllib.request.build_opener(_NoRedirect)

    def fetch(url: str) -> tuple[int, Any]:
        req = urllib.request.Request(
            api_base.rstrip("/") + url, headers={"Cookie": cookie} if cookie else {}
        )
        try:
            with opener.open(req, timeout=30) as resp:
                body = resp.read()
                try:
                    return (int(resp.status), json.loads(body))
                except ValueError:
                    return (int(resp.status), None)
        except urllib.error.HTTPError as err:
            # an error status carries its own words: a removed passage is a 404 WITH source_state (SRC.1; first real run)
            try:
                return (int(err.code), json.loads(err.read()))
            except (ValueError, OSError):
                return (int(err.code), None)
        except OSError:
            return (0, None)

    return fetch


def _leg_and_phase(args: argparse.Namespace):
    leg = load_legs()[args.leg]
    if args.phase not in leg.phases:
        raise SystemExit(
            f"w11del: refused: leg {leg.name} is not read at phase {args.phase} (its phases: {', '.join(leg.phases)})"
        )
    return leg


def _load_snapshot(args: argparse.Namespace):
    snap_dir = Path(args.snapshot).resolve()
    if not (snap_dir / "snapshot.json").exists():
        raise SystemExit("w11del: refused: no snapshot.json in the --snapshot directory")
    snap = json.loads((snap_dir / "snapshot.json").read_text(encoding="utf-8"))
    files_path, vec_path = (
        snap_dir / "local-only" / "files-before.json",
        snap_dir / "local-only" / "vectors.json",
    )
    files_before = (
        json.loads(files_path.read_text(encoding="utf-8")) if files_path.exists() else None
    )
    vectors = json.loads(vec_path.read_text(encoding="utf-8")) if vec_path.exists() else None
    return snap, files_before, vectors


def cmd_check(args: argparse.Namespace) -> int:
    leg = _leg_and_phase(args)
    snap, files_before, vectors = _load_snapshot(args)
    exp, contract = load_expectations(), load_contract(Path(args.contract))
    conn = _open(_engine(), args.expect_db, read_only=True, timeout_s=args.timeout_s)
    try:
        if snap.get("store_id"):
            conn.execute(text("SELECT set_config('km.store', :s, true)"), {"s": snap["store_id"]})
        ctx = Ctx(
            conn=conn,
            snap=snap,
            exp=exp,
            contract=contract,
            leg=leg,
            phase=args.phase,
            product=load_product_registry(contract, leg.policy),
            files_before=files_before,
            vectors=vectors,
            fetch=_fetcher(args.api_base, args.cookie_file),
            require_contract=not args.allow_contract_stubs,
            toml=_toml(args.km_toml),
        )
        results = run_checks(ctx)
        acts = "on" if ctx.acts_on else "off"
    finally:
        conn.rollback()
        conn.close()
    verdict = decide(results, leg.groups, stubs_allowed=bool(args.allow_contract_stubs))
    report = render(results, verdict, f"leg={leg.name} phase={args.phase} conflict_acts={acts}")
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(report, encoding="utf-8")
    sys.stdout.write(report)
    return EXIT[verdict.verdict]


def cmd_plant_check(args: argparse.Namespace) -> int:
    """The generic known-bad arms on a clone's own end state; everything is rolled back."""
    if not ALLOWED_DB.match(args.expect_db):
        raise SystemExit(
            f"w11del plant-check: refused on {args.expect_db!r} (a lane or clone database only)"
        )
    leg = _leg_and_phase(args)
    snap, files_before, vectors = _load_snapshot(args)
    exp, contract = load_expectations(), load_contract(Path(args.contract))
    toml = _toml(args.km_toml)
    conn = _open(_engine(), args.expect_db, read_only=False, timeout_s=args.timeout_s)
    try:

        def read() -> list:
            ctx = Ctx(
                conn=conn,
                snap=snap,
                exp=exp,
                contract=contract,
                leg=leg,
                phase=args.phase,
                product=load_product_registry(contract, leg.policy),
                files_before=files_before,
                vectors=vectors,
                fetch=_fetcher(args.api_base, args.cookie_file),
                require_contract=not args.allow_contract_stubs,
                toml=toml,
            )
            return run_checks(ctx)

        # the plants are read ON A KNOWN-GOOD: an end state that does not itself read PASS proves nothing planted
        base = decide(read(), leg.groups, stubs_allowed=bool(args.allow_contract_stubs))
        good = base.verdict in (VERDICT_PASS, VERDICT_REHEARSAL)
        rows = plant_and_check(conn, snap, contract, leg.groups, read) if good else []
    finally:
        conn.rollback()  # ALWAYS: a plant is never committed
        conn.close()
    print(
        f"ONSTORE-BASE verdict={base.verdict} failing={len(base.failing)} unread={len(base.unread)}"
    )
    if not good:
        print(
            "ONSTORE-COUNT arms=0 as_declared=0 rows_committed=0 :: the unplanted end state is not a known-good"
        )
        return 2
    for row in rows:
        print(row.line())
    bad = [r for r in rows if r.outcome != "as-declared"]
    print(f"ONSTORE-COUNT arms={len(rows)} as_declared={len(rows) - len(bad)} rows_committed=0")
    return 0 if not bad else 1


def cmd_proof(args: argparse.Namespace) -> int:
    engine = _engine()
    with engine.connect() as conn:
        got = str(conn.execute(text("SELECT current_database()")).scalar_one())
        conn.rollback()
    if got != args.expect_db:
        raise SystemExit(
            f"w11del: refused: connected to {got!r}, --expect-db says {args.expect_db!r}"
        )
    outcome = run_proof(
        engine,
        Path(args.out).resolve() if args.out else None,
        Path(args.tmp_root).resolve() if args.tmp_root else None,
    )
    sys.stdout.write(outcome.files.get("C3.out", ""))
    for p in outcome.problems:
        print(f"PROOF-PROBLEM {p}")
    print(f"PROOF {'PROVEN' if outcome.ok else 'NOT-PROVEN'} problems={len(outcome.problems)}")
    return 0 if outcome.ok else 1


def cmd_list_checks(args: argparse.Namespace) -> int:
    body = render_list(
        {p: expected_tables(path) for p, path in EXPECTED_SCHEMAS.items()}, load_expectations()
    )
    if args.out:
        Path(args.out).write_text(body, encoding="utf-8")
    sys.stdout.write(body)
    return 0


def cmd_census(args: argparse.Namespace) -> int:
    got = census(
        {p: expected_tables(path) for p, path in EXPECTED_SCHEMAS.items()}, load_expectations()
    )
    for kind, names in sorted(got.items()):
        print(f"CENSUS {kind}={len(names)} :: {','.join(names) or '-'}")
    behind = sum(len(v) for v in got.values())
    print(
        f"CENSUS-VERDICT card_rows_owed={behind} {'CLEAN' if behind == 0 else 'BEHIND-THE-SCHEMA'}"
    )
    return 1 if (behind and args.strict) else 0


def cmd_contract_status(args: argparse.Namespace) -> int:
    contract = load_contract(Path(args.contract))
    stubs = contract.stubs()
    for s in sorted(contract.raw):
        print(f"CONTRACT section={s} status={'stub' if contract.is_stub(s) else 'fixed'}")
    legs = load_legs()
    for name, leg in sorted(legs.items()):
        waits = [s for s in leg.contract_sections if contract.is_stub(s)]
        print(
            f"CONTRACT-LEG leg={name} stub_sections_it_reads={len(waits)} :: {','.join(waits) or '-'}"
        )
    exp = load_expectations()
    pending = sorted(t for t, row in exp.tables.items() if row.pending)
    print(
        f"CONTRACT-COUNT sections={len(contract.raw)} stubs={len(stubs)} pending_tables={len(pending)}"
    )
    return 0


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # a usage error is a refusal (3), never NO READING's code (2)
        self.print_usage(sys.stderr)
        raise SystemExit(f"w11del: refused: {message}")


def build_parser() -> argparse.ArgumentParser:
    from w11del.expect import CONTRACT_PATH

    ap = _Parser(
        prog="w11del", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="verb", required=True, parser_class=_Parser)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--expect-db", required=True, help="must equal current_database()")
        p.add_argument("--timeout-s", type=int, default=900)
        p.add_argument("--contract", default=str(CONTRACT_PATH))
        p.add_argument(
            "--km-toml",
            default=str(REPO / "km.toml"),
            help="the km.toml of the STORE's tree (the levers a read depends on are read from it)",
        )

    p = sub.add_parser("snapshot")
    common(p)
    p.add_argument("--leg", required=True)
    p.add_argument("--doc-id", action="append")
    p.add_argument("--doc-ids-file")
    p.add_argument(
        "--held-doc-id", action="append", help="a held newer version (R2-DIRECT, R2-BESIDE)"
    )
    p.add_argument("--store-id")
    p.add_argument("--out", required=True)
    p.add_argument("--source-root", action="append")
    p.add_argument("--raw-root")
    p.add_argument("--derived-root")
    p.add_argument("--vectors", type=int, default=5)
    p.add_argument(
        "--hash-sources",
        action="store_true",
        help="hash every file of the source roots (a small root)",
    )
    p.set_defaults(fn=cmd_snapshot)

    for verb, fn in (("check", cmd_check), ("plant-check", cmd_plant_check)):
        p = sub.add_parser(verb)
        common(p)
        p.add_argument("--leg", required=True)
        p.add_argument("--phase", required=True, choices=PHASES)
        p.add_argument("--snapshot", required=True, help="the directory `snapshot` wrote")
        p.add_argument("--api-base")
        p.add_argument("--cookie-file")
        p.add_argument(
            "--allow-contract-stubs",
            action="store_true",
            help="a rehearsal only: the verdict word is REHEARSAL, the exit code 3",
        )
        if verb == "check":
            p.add_argument("--out")
        p.set_defaults(fn=fn)

    p = sub.add_parser("proof")
    p.add_argument("--expect-db", required=True, help="must equal current_database()")
    p.add_argument("--out")
    p.add_argument("--tmp-root", help="where the proof's temporary file trees are made")
    p.set_defaults(fn=cmd_proof)

    p = sub.add_parser("list-checks")
    p.add_argument("--out")
    p.set_defaults(fn=cmd_list_checks)

    p = sub.add_parser("census")
    p.add_argument(
        "--strict", action="store_true", help="exit 1 when the card is behind the schema files"
    )
    p.set_defaults(fn=cmd_census)

    p = sub.add_parser("contract-status")
    p.add_argument("--contract", default=str(CONTRACT_PATH))
    p.set_defaults(fn=cmd_contract_status)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    """Run one verb. A refusal (a message) exits 3; an exception exits 4 and prints its CLASS only."""
    try:
        args = build_parser().parse_args(argv)
        if getattr(args, "leg", None) is not None and args.leg not in load_legs():
            raise SystemExit(f"w11del: refused: unknown leg {args.leg!r}")
        return int(args.fn(args))
    except SystemExit as stop:
        if isinstance(stop.code, str):
            print(stop.code, file=sys.stderr)
            return EXIT_REFUSED
        raise
    except Exception as exc:
        if (
            os.environ.get("W11DEL_TRACEBACK") == "1"
        ):  # a lane database only: a message can carry ids
            raise
        print(f"w11del: TOOL FAULT: {type(exc).__name__}", file=sys.stderr)
        return EXIT_TOOL_FAULT
