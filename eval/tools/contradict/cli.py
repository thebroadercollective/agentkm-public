"""``python -m contradict <verb>`` (PYTHONPATH=$PWD/src:$PWD/eval/tools). Every verb is zero model cost; none dispatches a
seat. Text-bearing outputs go under <run-root>/local-only/ (LANE.09); stdout is counts only (EVAL.14)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from km.common.jsonl import read_jsonl

from . import const as K
from .const import Refused


def _salt(p: Path) -> str:
    s = p.read_text(encoding="utf-8").strip()
    if len(s) < 16:
        raise Refused(f"{p}: a salt of at least 16 characters")
    return s


def _jsonl(paths: list[Path]) -> list[dict]:
    out: list[dict] = []
    for p in paths:
        out += read_jsonl(p)
    return out


def main(argv: list[str] | None = None) -> int:  # noqa: PLR0915 - one dispatcher
    ap = argparse.ArgumentParser(prog="contradict", description=__doc__)
    sub = ap.add_subparsers(dest="verb", required=True)
    m = sub.add_parser("manifest", help="write a frozen slot manifest")
    m.add_argument("--wave", choices=("canary", "wave1"), required=True)
    m.add_argument("--salt-file", type=Path, required=True)
    m.add_argument("--genuine", type=int, help="wave1: the S-1 row (32 | 60), required")
    m.add_argument(
        "--look", type=int, help="wave1: the written look-alike n a box (40 | 56 | W), required"
    )
    m.add_argument("--out", type=Path, required=True)
    a = sub.add_parser("stage-author-canary", help="the canary's four author shards")
    a.add_argument("--manifest", type=Path, required=True)
    a.add_argument("--root", type=Path, required=True, help="<run-root>/local-only")
    a.add_argument("--agents-dir", type=Path, required=True, help="the installed seat definitions")
    k = sub.add_parser(
        "stage-keyer-canary",
        help="the canary's four keyer shards (box-type cases that passed the audit)",
    )
    k.add_argument("--manifest", type=Path, required=True)
    k.add_argument("--author-out", type=Path, nargs="+", required=True)
    k.add_argument("--read-salt-file", type=Path, required=True)
    k.add_argument("--root", type=Path, required=True)
    k.add_argument("--agents-dir", type=Path, required=True, help="the installed seat definitions")
    u = sub.add_parser("audit", help="the C2 item audit of author outputs")
    u.add_argument("--manifest", type=Path, required=True)
    u.add_argument("--records", type=Path, nargs="+", required=True)
    u.add_argument("--out", type=Path, required=True, help="AUDIT.json under local-only")
    c = sub.add_parser("canary-check", help="CARD 10's key stop rule")
    c.add_argument("--manifest", type=Path, required=True)
    c.add_argument("--author-out", type=Path, nargs="+", required=True)
    c.add_argument("--keyer-out", type=Path, nargs="+", required=True)
    c.add_argument(
        "--map",
        type=Path,
        required=True,
        help="the keyer wave's item map (local-only/maps/<wave>.json)",
    )
    t = sub.add_parser("meter", help="METER.txt, FIT.json and EXPOSURE.json")
    t.add_argument("--root", type=Path, required=True)
    t.add_argument("--transcripts", type=Path, nargs="+", required=True)
    t.add_argument("--exposure", type=Path)
    t.add_argument("--out", type=Path, required=True)
    s = sub.add_parser("score", help="one arm's print")
    s.add_argument("--units", type=Path, nargs="+", required=True)
    s.add_argument("--key", type=Path, required=True)
    for x in ("--s1", "--s2", "--s3"):
        s.add_argument(x, required=True)
    s.add_argument("--arm", required=True)
    s.add_argument("--out", type=Path, required=True)
    b = sub.add_parser("census", help="B-0 (zero model, read only, on a named clone)")
    b.add_argument("--expect-db", required=True)
    b.add_argument("--toml", type=Path, default=Path(__file__).resolve().parents[3] / "km.toml")
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--batch", type=int, default=200)
    ld = sub.add_parser(
        "load",
        help="load written cases into a named throwaway store; --live: the canary exposure leg",
    )
    ld.add_argument("--manifest", type=Path, required=True)
    ld.add_argument(
        "--records",
        type=Path,
        nargs="+",
        required=True,
        help="author outputs that passed the item audit",
    )
    ld.add_argument("--expect-db", required=True)
    ld.add_argument("--live", action="store_true")
    ld.add_argument("--run-root", type=Path, required=True)
    ld.add_argument("--workers", type=int, default=4)
    z = sub.add_parser("zero", help="Z1, Z2, the stub half of Z3")
    z.add_argument("--out", type=Path)
    ns = ap.parse_args(argv)
    try:
        return _run(ns)
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2


def _run(ns: argparse.Namespace) -> int:  # noqa: PLR0911, PLR0912 - one dispatcher
    from . import manifest as M

    if ns.verb == "manifest":
        if ns.wave == "wave1" and (ns.genuine is None or ns.look is None):
            raise Refused(
                "wave1 needs its size row: --genuine and --look (the owner's S-1 / S-2 answers and W)"
            )
        salt = _salt(ns.salt_file)
        slots = (
            M.canary(salt)
            if ns.wave == "canary"
            else M.wave1(salt, genuine_n=ns.genuine, look_n=ns.look)
        )
        p = (
            M.check(slots, genuine_n=ns.genuine, look_n=ns.look)
            if ns.wave == "wave1"
            else M.check(slots)
        )
        if p:
            raise Refused("; ".join(p))
        sha = M.write(
            ns.out,
            slots,
            salt=salt,
            sizes={"genuine": ns.genuine, "look": ns.look} if ns.wave == "wave1" else {},
        )
        print(f"manifest {ns.wave}: {len(slots)} slots, sha256 {sha}")
        return 0
    if ns.verb == "stage-author-canary":
        from . import stage as ST

        slots = M.read(ns.manifest)
        if {s.wave for s in slots} != {"canary"}:
            raise Refused("not the canary manifest")
        print(
            json.dumps(
                ST.stage(
                    ns.root,
                    seat="author",
                    wave="ca-author",
                    shards=ST.canary_author_shards(slots),
                    canary=True,
                    agents_dir=ns.agents_dir,
                )
            )
        )
        return 0
    if ns.verb == "stage-keyer-canary":
        from . import audit as A
        from . import stage as ST

        slots = M.read(ns.manifest)
        recs = [r for r in _jsonl(ns.author_out) if r.get("status") == "written"]
        res = A.audit_wave(recs, M.by_id(slots), A.product_detector())
        cases = {r["slot"]: r for r in recs if not res["by_slot"].get(r["slot"])}
        shards, imap = ST.keyer_shards(
            slots,
            cases,
            read_salt=_salt(ns.read_salt_file),
            prefix="ck1",
            size=K.CANARY_KEYER_SHARD,
        )
        print(
            json.dumps(
                ST.stage(
                    ns.root,
                    seat="keyer",
                    wave="ck1",
                    shards=shards,
                    canary=True,
                    item_map=imap,
                    agents_dir=ns.agents_dir,
                    slot_ids=[s.slot for s in slots],
                )
            )
        )
        return 0
    if ns.verb == "audit":
        from . import audit as A

        slots = M.read(ns.manifest)
        res = A.audit_wave(_jsonl(ns.records), M.by_id(slots), A.product_detector())
        if "local-only" not in ns.out.absolute().parts:
            raise Refused("AUDIT.json carries slot ids: under local-only (LANE.09)")
        ns.out.write_text(json.dumps(res, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps({k: v for k, v in res.items() if k != "by_slot"}, sort_keys=True))
        return 0
    if ns.verb == "canary-check":
        from . import keymerge as KM

        slots = M.read(ns.manifest)
        author = {
            r["slot"]: KM.author_key(r)
            for r in _jsonl(ns.author_out)
            if r.get("status") == "written"
        }
        keyer = KM.read_keyer(_jsonl(ns.keyer_out), json.loads(ns.map.read_text(encoding="utf-8")))
        res = KM.canary_check(author, keyer, [s.slot for s in slots if s.part == "box"])
        print(res["line"])
        print(res["cannot_tell_line"])
        return 0 if res["verdict"] == "GO" else 1
    if ns.verb == "meter":
        from . import meter as MT

        for line in MT.run(ns.root, ns.transcripts, ns.exposure, ns.out):
            print(line)
        return 0
    if ns.verb == "score":
        from . import keymerge as KM
        from . import score as S

        text, broken = S.report(
            S.load_units(ns.units), KM.load_sealed(ns.key), S.rules(ns.s1, ns.s2, ns.s3), arm=ns.arm
        )
        print(
            f"score {ns.arm}: sha256 {S.write(ns.out, text)}"
            + (" | PROOF BROKEN: the spend stops" if broken else "")
        )
        return 1 if broken else 0
    if ns.verb == "census":
        from km.common.config import driver_dsn, dsn_database
        from km.common.db import get_engine

        from . import census as CS

        # OI-570: the DSN comes from the process environment only (an unset one refuses: no /etc/km/env fallback, so
        # never production km), and it must name the clone --expect-db names before any engine is built; census.guard_db
        # then asserts current_database() on the connection.
        dsn = driver_dsn()
        db = dsn_database(dsn) or ""
        if db != ns.expect_db or not CS.CLONE_PATTERN.match(db):
            raise Refused(
                f"KM_DATABASE_URL names {db!r}: the census runs only on the named clone --expect-db {ns.expect_db!r}"
            )
        for line in CS.run(
            get_engine(), expect_db=ns.expect_db, toml_path=ns.toml, out_dir=ns.out, batch=ns.batch
        ):
            print(line)
        return 0
    if ns.verb == "load":
        from . import audit as A
        from . import loader as LD

        slots = M.by_id(M.read(ns.manifest))
        recs = [r for r in _jsonl(ns.records) if r.get("status") == "written"]
        res = A.audit_wave(recs, slots, A.product_detector())
        if res["failed"]:
            raise Refused(f"{res['failed']} record(s) fail the item audit: load only audited cases")
        print(
            json.dumps(
                LD.load(
                    recs,
                    slots,
                    expect_db=ns.expect_db,
                    live=ns.live,
                    run_root=ns.run_root,
                    workers=ns.workers,
                )
            )
        )
        return 0
    if ns.verb == "zero":
        from . import zero as Z

        return Z.run(ns.out)
    raise Refused(f"verb {ns.verb}")
