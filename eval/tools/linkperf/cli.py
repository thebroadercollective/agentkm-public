"""``python -m linkperf.cli <subcommand>`` (PYTHONPATH=$PWD/src:$PWD/eval/tools). Every database read is one READ ONLY
transaction with a statement timeout on a COPY (production and personal stores are refused); the two scratch acts
(``light``, ``requeue``) refuse any database that is not a scratch copy. Text-bearing files go under ``local-only/``.

  frame        --out DIR/local-only/... --since T --until T --per-cell N --seed S [--strata ...] --format NAME=SPEC ...
  sweep        --requests F --out DIR --serve LABEL --linking-ended [--levels ...] [--per-level N] [--tolerance X]
  mix          --requests F --out DIR --serve LABEL --linking-ended --kind prompt|reply [--level N]
  second-look  --requests F --out DIR --serve LABEL --linking-ended [--level N]
  compare      --on F --off F --tolerance X --out F
  paired       --frame-dir DIR --out DIR --switches SPEC --linking-ended [--today] [--reverse] [--pack-env VAR] ...
  invariance   --one F --two F --out F                 (Q-2: the same pairs in two groupings and orders)
  groups-export --out DIR --since T --until T --seed S  (B5 groups drawn from the FINAL store's log, ids only)
  groups-ask   --groups F --out DIR --switches SPEC --linking-ended   (asked on a PRE-LINK copy, both directions)
  arm          --docs F --label A|B --out F [--ledger-root DIR] [--since T] [--cap N]
  ratio        --a F --b F --out F [--weights F] [--by source_type|language]
  aa           --prod F --rerun F --tolerance X --out F
  store-diff   --a-env VAR --b-env VAR --since T --out F
  html-zero    --entities F --t0 T --t1 T
  light        --cells c1,c2 --switches SPEC --root ROOT --d-row D --reason TEXT
  requeue

A SPEC is the [graph.link] switches: ``reply=compact,sides=once,group=true,pack=compact`` ("" = today's plane)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, create_engine

from linkperf import common, frame, groups, paired, replay, timed


def _engine(env: str = "KM_DATABASE_URL") -> Any:
    url = os.environ[env]
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    return create_engine(url)


def _read_copy(conn: Connection, expect: str | None) -> str:
    name = common.readable_copy(conn)
    if expect and name != expect:
        raise common.Refused(f"connected to {name!r}, expected {expect!r}")
    common.read_only(conn)
    return name


def _toml(spec: str) -> dict[str, Any]:
    from km.common.config import load_config

    return frame.candidate_toml(load_config().toml, frame.parse_switches(spec))


def _client() -> Any:
    from km.common.config import load_config
    from km.common.llm import LLMClient

    return LLMClient(load_config(), purpose=replay.PURPOSE)


def _need_run_root(args: argparse.Namespace) -> Path:
    if not args.linking_ended:
        raise common.Refused(
            "the engine test runs only after linking has ended (owner R-147-295 S1-3): say so with --linking-ended"
        )
    root = os.environ.get("KM_GATEWAY_LEDGER_DIR")
    if not root:
        raise common.Refused(
            "set KM_GATEWAY_LEDGER_DIR to this run's root: its gateway rows are part of the reading"
        )
    return Path(root)


def _cap(model: str) -> int | None:
    try:
        from km.claims.adjudication.campaign import cap_of

        return cap_of(model)
    except Exception:  # noqa: BLE001 - the cap is a label on the reading, not a condition of it
        return None


def cmd_frame(args: argparse.Namespace) -> int:
    out = common.local_only(args.out)
    eng = _engine()
    with eng.connect() as conn:
        db = _read_copy(conn, args.expect_db)
        drawn, manifest = frame.draw(
            conn,
            since=args.since,
            until=args.until,
            per_cell=args.per_cell,
            seed=args.seed,
            strata=args.strata,
        )
        packs, left_out = frame.build_packs(conn, drawn)
        conn.rollback()
    manifest["after_same_refused_check"] = frame.after_same_check(drawn)
    common.write_jsonl(out / "frame.jsonl", (p.as_json() for p, _pk in packs))
    manifest.update(database=db, left_out=dict(left_out), pairs=len(packs), formats={})
    for spec in args.format or ["old="]:
        name, _, switches = spec.partition("=")
        reqs = frame.capture(packs, _toml(switches), label=name)
        n = common.write_jsonl(out / f"requests-{name}.jsonl", reqs)
        manifest["formats"][name] = {
            "switches": switches,
            "requests": n,
            "sides": frame.saving(reqs),
            "scoring_sha": reqs[0]["scoring_sha"] if reqs else None,
        }
    common.write_json(out / "manifest.json", manifest)
    print(json.dumps({k: manifest[k] for k in ("pairs", "formats", "left_out")}, indent=1))
    return 0


def _load(path: str, kinds: list[str] | None) -> list[dict[str, Any]]:
    reqs = list(common.read_jsonl(Path(path)))
    return [r for r in reqs if not kinds or r["kind"] in kinds]


def _fresh_pool(
    args: argparse.Namespace, out: Path, pool: list[dict[str, Any]]
) -> tuple[Path, list[Any], int]:
    """The requests not yet sent under this serve (``--out`` holds the serve's registry): never a warm prompt."""
    path = replay.sent_path(out, args.serve)
    left = replay.fresh(pool, replay.load_sent(path))
    return path, left, len(pool) - len(left)


def cmd_sweep(args: argparse.Namespace) -> int:
    root = _need_run_root(args)
    out = common.local_only(args.out)
    registry, pool, already = _fresh_pool(args, out, _load(args.requests, args.kinds))
    cap = _cap(args.model)
    client = _client()
    slices = replay.pool_slices(pool, args.levels, args.per_level, seed=args.seed)
    stats, all_calls = [], []
    for level in args.levels:
        calls = replay.run_level(
            client, slices[level], level=level, model=args.model, label=args.serve, read=True
        )
        replay.join_ledger(calls, replay.ledger_records(root, f"linkperf:{args.serve}:{level}:"))
        stats.append(replay.level_stats(calls, level, cap=cap))
        replay.record_sent(registry, {c.rid for c in calls})
        all_calls += calls
        print(json.dumps(stats[-1]), flush=True)
    report = {
        "serve": args.serve,
        "model": args.model,
        "dispatcher_cap": cap,
        "pool": len(pool),
        "already_sent_under_this_serve": already,
        "reused": len(pool) < len(args.levels) * args.per_level,
        "levels": stats,
        "knee_completion": replay.knee(stats, key="completion_tok_per_s", tolerance=args.tolerance),
        "knee_decisions": replay.knee(stats, key="decisions_per_s", tolerance=args.tolerance),
        "not_heard_by_cell": replay.not_heard(all_calls, {r["rid"]: r for r in pool}),
    }
    common.write_json(out / f"sweep-{args.serve}.json", report)
    common.write_jsonl(out / f"sweep-{args.serve}-calls.jsonl", replay.calls_json(all_calls))
    return 0


def cmd_mix(args: argparse.Namespace) -> int:
    root = _need_run_root(args)
    out = common.local_only(args.out)
    registry, pool, already = _fresh_pool(args, out, _load(args.requests, args.kinds))
    need = args.bins * args.per_bin if args.kind == "prompt" else len(args.caps) * args.per_bin
    if len(pool) < need:
        raise common.Refused(
            f"only {len(pool)} requests not yet sent under serve {args.serve!r} ({already} were); the mix needs {need} "
            "fresh ones: run the mixes before the sweeps, or draw a larger frame"
        )
    client = _client()
    calls: list[replay.Call] = []
    if args.kind == "prompt":
        units = replay.prompt_mix(pool, args.bins, args.per_bin)
        calls = replay.run_level(
            client,
            units,
            level=args.level,
            model=args.model,
            label=f"{args.serve}-prompt",
            max_tokens=args.short,
        )
    else:
        # a DISJOINT set of prompts a cap: a later cap never runs on a prefix an earlier one warmed
        per_cap = replay.pool_slices(pool, args.caps, args.per_bin, seed=args.seed)
        for cap in args.caps:
            calls += replay.run_level(
                client,
                [{**r, "looks": 1} for r in per_cap[cap]],
                level=args.level,
                model=args.model,
                label=f"{args.serve}-reply{cap}",
                max_tokens=cap,
            )
    replay.record_sent(registry, {c.rid for c in calls})
    replay.join_ledger(calls, replay.ledger_records(root, f"linkperf:{args.serve}-"))
    report = {
        "serve": args.serve,
        "fresh_pool": len(pool),
        "already_sent_under_this_serve": already,
        "kind": args.kind,
        "level": args.level,
        "fit": replay.fit_costs(calls),
    }
    common.write_json(out / f"mix-{args.serve}-{args.kind}.json", report)
    common.write_jsonl(out / f"mix-{args.serve}-{args.kind}-calls.jsonl", replay.calls_json(calls))
    print(json.dumps(report["fit"], indent=1))
    return 0


def cmd_second_look(args: argparse.Namespace) -> int:
    _need_run_root(args)
    out = common.local_only(args.out)
    registry, fresh, already = _fresh_pool(args, out, _load(args.requests, ["pass1"]))
    pool = [{**r, "looks": 2} for r in fresh]
    if not pool:
        raise common.Refused(
            f"no pass-1 request left unsent under serve {args.serve!r} ({already} were)"
        )
    calls = replay.run_level(
        _client(), pool, level=args.level, model=args.model, label=f"{args.serve}-look", read=True
    )
    replay.record_sent(registry, {c.rid for c in calls})
    rows = replay.look_rows(calls, {r["rid"]: r for r in pool})
    report = {
        "serve": args.serve,
        "level": args.level,
        "fresh_pool": len(pool),
        "already_sent_under_this_serve": already,
        "rates": replay.look_rates(rows, bar=args.bar),
        "not_heard_by_cell": replay.not_heard(calls, {r["rid"]: r for r in pool}),
    }
    common.write_json(out / f"second-look-{args.serve}.json", report)
    common.write_jsonl(out / f"second-look-{args.serve}-pairs.jsonl", rows)
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    on = json.loads(Path(args.on).read_text())["rates"]
    off = json.loads(Path(args.off).read_text())["rates"]
    report = replay.compare(on, off, tolerance=args.tolerance)
    common.write_json(Path(args.out), report)
    print(json.dumps({"named": report["named"]}))
    return 0


def _engine_guard(args: argparse.Namespace) -> None:
    """REVIEW-OPUS-r1 m1: every command that calls the engine waits for linking to end (it shares km-extract-1)."""
    if not args.linking_ended:
        raise common.Refused(
            "this command calls km-extract-1, which linking still uses: say linking has ended with --linking-ended"
        )


def cmd_paired(args: argparse.Namespace) -> int:
    from km.graph.link import decide as D

    _engine_guard(args)
    src = Path(args.frame_dir)
    out = common.local_only(args.out)
    pairs = [frame.pair_from_json(r) for r in common.read_jsonl(src / "frame.jsonl")]
    # --pack-env: the packs are built on a PRE-LINK copy from each pair's own recorded evidence, so a pair merged since
    # still stands apart there: the LOST-MERGE direction is read (REVIEW-FABLE-PROMPTS-r1 P6)
    with _engine(args.pack_env).connect() as conn:
        _read_copy(conn, args.expect_db)
        drawn = (
            frame.rows_of(pairs)
            if args.pack_env != "KM_DATABASE_URL"
            else frame.by_ids(conn, pairs)
        )
        packs, left_out = frame.build_packs(conn, drawn)
        conn.rollback()
    client = _client()
    rows = paired.decide(
        client,
        packs,
        D.configure(_toml(args.switches)).screened(),
        width=args.width,
        label="candidate",
        reverse=args.reverse,
    )
    if args.today:
        today = paired.decide(
            client, packs, D.configure(_toml("")).screened(), width=args.width, label="today"
        )
        by = {r["pair"]: r for r in today}
        rows = [
            {**r, **{k: v for k, v in by[r["pair"]].items() if k.startswith("today")}} for r in rows
        ]
    common.write_jsonl(out / "paired.jsonl", rows)
    report: dict[str, Any] = {
        # beside every figure: what the frame could not hold (one_whole_now = a merge made since, not read here)
        "left_out": dict(sorted(left_out.items())),
        "pack_db": args.pack_env,
        "reverse": args.reverse,
        "candidate": paired.summarize(rows, label="candidate"),
        "candidate_notches": paired.notches(rows, label="candidate"),
    }
    if args.today:
        report["today_again"] = paired.summarize(rows, label="today")
        report["today_again_notches"] = paired.notches(rows, label="today")
    common.write_json(out / "paired-summary.json", report)
    common.write_jsonl(
        out / "linkq-units.jsonl", paired.units(rows, concordant=args.concordant, seed=args.seed)
    )
    return 0


def cmd_invariance(args: argparse.Namespace) -> int:
    one = list(common.read_jsonl(Path(args.one)))
    two = list(common.read_jsonl(Path(args.two)))
    report = paired.invariance(one, two)
    common.write_json(Path(args.out), report)
    print(json.dumps(report["by_cell"]))
    return 0


def cmd_groups_export(args: argparse.Namespace) -> int:
    out = common.local_only(args.out)
    with _engine().connect() as conn:
        _read_copy(conn, args.expect_db)
        specs, manifest = groups.export(
            conn, since=args.since, until=args.until, seed=args.seed, per_cell=args.per_cell
        )
        conn.rollback()
    common.write_jsonl(out / "groups.jsonl", specs)
    common.write_json(out / "groups-manifest.json", manifest)
    print(json.dumps(manifest))
    return 0


def cmd_groups_ask(args: argparse.Namespace) -> int:
    from km.graph.link import decide as D

    _engine_guard(args)
    out = common.local_only(args.out)
    specs = list(common.read_jsonl(Path(args.groups)))
    with _engine().connect() as conn:
        _read_copy(conn, args.expect_db)
        built, left_out = groups.build(conn, specs)
        conn.rollback()
    serve = D.configure(_toml(args.switches)).screened()
    results = groups.ask(_client(), built, serve, width=args.width)
    common.write_jsonl(out / "groups-asked.jsonl", results)
    report = {
        "left_out": dict(left_out),
        "scoring_sha": serve.scoring_sha,
        **groups.summarize(results),
    }
    common.write_json(out / "groups-summary.json", report)
    print(json.dumps({"wrong_confirmations": len(report["wrong_confirmations"])}))
    return 0


def cmd_arm(args: argparse.Namespace) -> int:
    from km.common import gateway_ledger

    docs = [line.strip() for line in Path(args.docs).read_text().splitlines() if line.strip()]
    ledger = gateway_ledger.read(args.ledger_root) if args.ledger_root else ()
    since = dt.datetime.fromisoformat(args.since) if args.since else None
    with _engine().connect() as conn:
        common.read_only(conn)
        arm = timed.arm_record(
            conn,
            docs,
            label=args.label,
            ledger=ledger,
            cap=args.cap,
            since=since,
            wall_from=dt.datetime.fromisoformat(args.wall_from) if args.wall_from else None,
        )
        conn.rollback()
    common.write_json(Path(args.out), timed.arm_to_json(arm))
    print(json.dumps(arm.summary(), indent=1, default=str))
    return 0


def cmd_ratio(args: argparse.Namespace) -> int:
    a = timed.arm_from_json(json.loads(Path(args.a).read_text()))
    b = timed.arm_from_json(json.loads(Path(args.b).read_text()))
    weights = json.loads(Path(args.weights).read_text())["fit"]["weights"] if args.weights else None
    report = {
        "all": timed.ratio(a, b, weights=weights),
        **({f"by_{args.by}": timed.ratio(a, b, weights=weights, by=args.by)} if args.by else {}),
    }
    common.write_json(Path(args.out), report)
    print(json.dumps(report["all"], indent=1, default=str))
    return 0


def cmd_aa(args: argparse.Namespace) -> int:
    p = timed.arm_from_json(json.loads(Path(args.prod).read_text()))
    r = timed.arm_from_json(json.loads(Path(args.rerun).read_text()))
    report = timed.aa_check(p, r, tolerance=args.tolerance)
    common.write_json(Path(args.out), report)
    print(json.dumps({"named": report["named"]}))
    return 0


def cmd_store_diff(args: argparse.Namespace) -> int:
    with _engine(args.a_env).connect() as a, _engine(args.b_env).connect() as b:
        common.read_only(a)
        common.read_only(b)
        report = timed.store_diff(a, b, since=args.since)
    common.write_json(Path(args.out), report)
    print(json.dumps({k: report[k] for k in ("merges", "by_cell", "gained_against_a_different")}))
    return 0


def cmd_html_zero(args: argparse.Namespace) -> int:
    ids = [line.strip() for line in Path(args.entities).read_text().splitlines() if line.strip()]
    with _engine().connect() as conn:
        common.read_only(conn)
        print(json.dumps(timed.html_zero_counts(conn, entity_ids=ids, t0=args.t0, t1=args.t1)))
    return 0


def cmd_light(args: argparse.Namespace) -> int:
    from km.graph.link import decide as D

    sha = D.configure(_toml(args.switches)).scoring_sha
    with _engine().begin() as conn:
        rows = timed.light_candidate(
            conn,
            [c for c in args.cells.split(",") if c],
            scoring_sha=sha,
            engine_root=args.root,
            d_row=args.d_row,
            reason=args.reason,
        )
    print(json.dumps({"scoring_sha": sha, "gate_rows": rows}))
    return 0


def cmd_requeue(_args: argparse.Namespace) -> int:
    with _engine().begin() as conn:
        print(json.dumps({"requeued_or_failed": timed.requeue_running(conn)}))
    return 0


def _levels(s: str) -> list[int]:
    return [int(x) for x in s.split(",") if x]


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="linkperf.cli", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("frame")
    f.add_argument("--out", required=True)
    f.add_argument("--expect-db")
    f.add_argument("--since", required=True)
    f.add_argument("--until", required=True)
    f.add_argument("--per-cell", type=int, default=200)
    f.add_argument("--seed", required=True)
    f.add_argument("--strata", nargs="+", default=list(frame.STRATA), choices=frame.STRATA)
    f.add_argument(
        "--format", action="append", help="NAME=SPEC, repeatable; 'old=' is today's plane"
    )
    f.set_defaults(fn=cmd_frame)

    for name, fn in (("sweep", cmd_sweep), ("mix", cmd_mix), ("second-look", cmd_second_look)):
        s = sub.add_parser(name)
        s.add_argument("--requests", required=True)
        s.add_argument("--out", required=True)
        s.add_argument(
            "--serve", required=True, help="the owner's stated serve, e.g. cap64-prefix-on"
        )
        s.add_argument("--model", default="km-extract-1")
        s.add_argument("--linking-ended", action="store_true")
        s.add_argument("--kinds", nargs="*", help="pass1 swap hypernym")
        s.add_argument("--seed", default="linkperf-t1")
        s.set_defaults(fn=fn)
        if name == "sweep":
            s.add_argument("--levels", type=_levels, default=list(replay.DEFAULT_LEVELS))
            s.add_argument("--per-level", type=int, default=192)
            s.add_argument("--tolerance", type=float, required=True, help="fixed beforehand")
        elif name == "mix":
            s.add_argument("--kind", choices=("prompt", "reply"), required=True)
            s.add_argument("--level", type=int, default=16)
            s.add_argument("--bins", type=int, default=6)
            s.add_argument("--per-bin", type=int, default=48)
            s.add_argument("--short", type=int, default=16)
            s.add_argument("--caps", type=_levels, default=[16, 64, 256])
        else:
            s.add_argument("--level", type=int, default=16)
            s.add_argument("--bar", type=float, default=0.90)

    c = sub.add_parser("compare")
    c.add_argument("--on", required=True)
    c.add_argument("--off", required=True)
    c.add_argument("--tolerance", type=float, required=True)
    c.add_argument("--out", required=True)
    c.set_defaults(fn=cmd_compare)

    p = sub.add_parser("paired")
    p.add_argument("--frame-dir", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--expect-db")
    p.add_argument("--seed", required=True)
    p.add_argument("--switches", required=True)
    p.add_argument("--today", action="store_true")
    p.add_argument("--width", type=int, default=16)
    p.add_argument("--concordant", type=int, default=50)
    p.add_argument(
        "--reverse", action="store_true", help="Q-2: each round's pairs in the other order"
    )
    p.add_argument(
        "--pack-env",
        default="KM_DATABASE_URL",
        help="build packs on this copy (a pre-link one: lost merges)",
    )
    p.add_argument("--linking-ended", action="store_true")
    p.set_defaults(fn=cmd_paired)

    inv = sub.add_parser("invariance")
    inv.add_argument("--one", required=True)
    inv.add_argument("--two", required=True)
    inv.add_argument("--out", required=True)
    inv.set_defaults(fn=cmd_invariance)

    ge = sub.add_parser("groups-export")
    ge.add_argument("--out", required=True)
    ge.add_argument("--expect-db")
    ge.add_argument("--since", required=True)
    ge.add_argument("--until", required=True)
    ge.add_argument("--seed", required=True)
    ge.add_argument("--per-cell", type=int, default=60)
    ge.set_defaults(fn=cmd_groups_export)

    ga = sub.add_parser("groups-ask")
    ga.add_argument("--groups", required=True)
    ga.add_argument("--out", required=True)
    ga.add_argument("--expect-db")
    ga.add_argument("--switches", required=True, help="must include group=true")
    ga.add_argument("--width", type=int, default=16)
    ga.add_argument("--linking-ended", action="store_true")
    ga.set_defaults(fn=cmd_groups_ask)

    a = sub.add_parser("arm")
    a.add_argument("--docs", required=True)
    a.add_argument("--label", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--ledger-root")
    a.add_argument("--since")
    a.add_argument(
        "--wall-from", help="arm A: the dump's time; attempts before it are work, not wall"
    )
    a.add_argument("--cap", type=int)
    a.set_defaults(fn=cmd_arm)

    r = sub.add_parser("ratio")
    r.add_argument("--a", required=True)
    r.add_argument("--b", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--weights")
    r.add_argument("--by", choices=("source_type", "language"))
    r.set_defaults(fn=cmd_ratio)

    aa = sub.add_parser("aa")
    aa.add_argument("--prod", required=True)
    aa.add_argument("--rerun", required=True)
    aa.add_argument("--tolerance", type=float, required=True)
    aa.add_argument("--out", required=True)
    aa.set_defaults(fn=cmd_aa)

    d = sub.add_parser("store-diff")
    d.add_argument("--a-env", required=True)
    d.add_argument("--b-env", required=True)
    d.add_argument("--since", required=True)
    d.add_argument("--out", required=True)
    d.set_defaults(fn=cmd_store_diff)

    h = sub.add_parser("html-zero")
    h.add_argument("--entities", required=True)
    h.add_argument("--t0", required=True)
    h.add_argument("--t1", required=True)
    h.set_defaults(fn=cmd_html_zero)

    li = sub.add_parser("light")
    li.add_argument("--cells", required=True)
    li.add_argument("--switches", required=True)
    li.add_argument("--root", required=True)
    li.add_argument("--d-row", required=True)
    li.add_argument("--reason", required=True)
    li.set_defaults(fn=cmd_light)

    rq = sub.add_parser("requeue")
    rq.set_defaults(fn=cmd_requeue)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return int(args.fn(args))
    except common.Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
