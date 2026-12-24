#!/usr/bin/env python3
"""attrkey: the property-key matching kit's command line (PLAN-ATTRNAMES-BUILD-r1.1, step 2).

    python eval/tools/attrkey/cli.py <command> --root <run root> ...

  init        write the run's one configuration (seed, the registered numbers; the pack cap may come later)
  packcap     add the pack leg's cap (rows a language) once its pilot has measured the throughput
  extract     read the clone once, read only, and write the population files      [database: a clone only]
  snapshot    the registry's sizes again, after the pass
  leg         one model leg of one language: propose | shortlist | d3 | pack       [model plane: --adapter live]
  assemble    join a language's legs into its signal table
  counts      the label-free counts of C2: accepts per method at every grid threshold
  c1          the guard half of the C1 audit on the table's names: spellings that must read the same (no model)
  draw        make a draw for the label round: fit | check | guardcheck | tail1 | short_tail | head | tail2 | head2
  fit         score the FIT labels: the language's d3 threshold
  freeze      fix the accept lists and the chain's order (the content of PREREG tag 1)
  score       the chain's verdicts so far, one fact a line
  sim         the confirmation rule's arithmetic (no input)
  dryrun      the whole route on a synthetic world with stub planes: no database, no model

Exit status: 0 done; 2 usage; 3 VOID (an engine moved during a leg); 4 REFUSED (a door did not open; nothing was
done); 5 INTERRUPTED (the plane stopped answering; resume the same command).

THE LIVE DOOR (EVAL.25). A leg calls the model plane only with ``--adapter live``; without it the command
refuses. The width has no default. Every text-bearing file goes under ``<root>/local-only/`` (LANE.09); what is
printed is counts only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from attrkey import legs as L
from attrkey import methods as M
from attrkey import population as P
from attrkey import rule as R
from attrkey import sampler as D
from attrkey import schema as S
from attrkey import scorer, sim
from attrkey.planes import Planes
from attrkey.table import TableError, load

REFUSALS = (
    L.LegRefused,
    D.DrawRefused,
    scorer.ScoreRefused,
    P.PopulationError,
    S.SchemaError,
    TableError,
)


def _print(key: str, obj: object) -> None:
    print(f"{key} {json.dumps(obj, ensure_ascii=False, sort_keys=True)}")


def _root(args: argparse.Namespace) -> Path:
    return Path(args.root).resolve()


def cmd_init(args: argparse.Namespace) -> int:
    cap = _cap(args.pack_cap) if args.pack_cap else None
    cfg = P.RunConfig(
        seed=args.seed,
        mass_min=args.mass_min,
        gap=args.gap,
        pack_confidence=args.pack_confidence,
        cosine_floor=args.cosine_floor,
        cosine_arm=args.cosine_arm,
        pack_cap=cap,
        langs=tuple(args.langs),
    )
    root = _root(args)
    P.write_config(root, cfg)
    _print("INIT", {"config_sha256": cfg.sha256(), "pack_cap": cap})
    return 0


def _cap(items: Sequence[str]) -> dict[str, int]:
    cap = {}
    for item in items:
        lang, _, n = item.partition("=")
        if lang not in S.LANGS or not n.isdigit():
            raise P.PopulationError(f"a pack cap is <language>=<rows>, not {item!r}")
        cap[lang] = int(n)
    return cap


def cmd_packcap(args: argparse.Namespace) -> int:
    cfg = P.set_pack_cap(_root(args), _cap(args.cap))
    _print("PACKCAP", {"config_sha256": cfg.sha256(), "pack_cap": dict(cfg.pack_cap or {})})
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    from attrkey import extract

    try:
        out = extract.run(_root(args), args.expect_db)
    except extract.ExtractRefused as exc:
        print(f"EXTRACT REFUSED: {exc}", file=sys.stderr)
        return L.EXIT_REFUSED
    _print(
        "EXTRACT",
        {k: out[k] for k in ("languages", "keys", "keys_left_out_no_example", "registry_before")},
    )
    return 0


def cmd_snapshot(args: argparse.Namespace) -> int:
    from attrkey import extract

    try:
        out = extract.run_snapshot(_root(args), args.expect_db, args.name)
    except extract.ExtractRefused as exc:
        print(f"SNAPSHOT REFUSED: {exc}", file=sys.stderr)
        return L.EXIT_REFUSED
    _print("SNAPSHOT", out)
    return 0 if out["unchanged"] else L.EXIT_VOID


def live_planes() -> Planes:
    from attrkey.bind import real_planes

    return real_planes()


def run_one_leg(
    root: Path,
    leg: str,
    lang: str,
    planes: Planes,
    *,
    width: int | None,
    restart: bool,
    allow_fallback_cap: bool = False,
) -> dict:
    kw = {"k": width, "restart": restart, "allow_fallback_cap": allow_fallback_cap}
    if leg == "propose":
        return L.run_propose(root, lang, planes, **kw)
    if leg == "shortlist":
        closes = L.run_embed(root, lang, planes, restart=restart)
        return {
            "embedded": {k: v["answered"] for k, v in closes.items()},
            **L.compute_shortlist(root, lang),
        }
    if leg == "d3":
        return L.run_d3(root, lang, planes, **kw)
    return L.run_pack(root, lang, planes, **kw)


def cmd_leg(args: argparse.Namespace) -> int:
    if args.adapter != "live":
        print(
            "LEG REFUSED: a leg calls the model plane; say so with --adapter live (there is no other adapter here: "
            "the stub plane runs under dryrun only)",
            file=sys.stderr,
        )
        return L.EXIT_REFUSED
    ledger = os.environ.get("KM_GATEWAY_LEDGER_DIR")
    if not ledger or _root(args) not in (Path(ledger).resolve(), *Path(ledger).resolve().parents):
        print(
            "LEG REFUSED: export KM_GATEWAY_LEDGER_DIR at a folder under the run root (plan A2): the pass's calls "
            "are recorded with the run, never in the production ledger",
            file=sys.stderr,
        )
        return L.EXIT_REFUSED
    print(
        f"# attrkey leg {args.leg} {args.lang}: --adapter live; width asked: {args.width}; counts only"
    )
    try:
        out = run_one_leg(
            _root(args),
            args.leg,
            args.lang,
            live_planes(),
            width=args.width,
            restart=args.restart,
            allow_fallback_cap=args.allow_fallback_cap,
        )
    except (
        L.LegRefused
    ) as exc:  # a door of the leg, the width resolver or the binding: nothing was sent
        print(f"LEG REFUSED: {exc}", file=sys.stderr)
        return L.EXIT_REFUSED
    except L.LegVoid as exc:
        print(f"LEG VOID: {exc}", file=sys.stderr)
        return L.EXIT_VOID
    except L.PlaneDown as exc:
        print(f"LEG INTERRUPTED: {exc}", file=sys.stderr)
        return L.EXIT_INTERRUPTED
    keep = (
        "answered",
        "errored",
        "units",
        "width",
        "max_in_flight_at_submit",
        "identity_start",
        "identity_end",
    )
    _print(
        f"LEG-{args.leg}-{args.lang}",
        {k: v for k, v in out.items() if k in keep or k not in ("stats", "stamp")},
    )
    return 0


def cmd_assemble(args: argparse.Namespace) -> int:
    wordlist = None
    if args.lang == "ru":
        from attrkey.guards import wordlist_index
        from km.claims.attribute_merge import _load_attribute_translations

        wordlist = wordlist_index(_load_attribute_translations())
    out = L.assemble(_root(args), args.lang, with_pack=not args.no_pack, wordlist=wordlist)
    _print(
        f"TABLE-{args.lang}", {k: v for k, v in out.items() if k not in ("legs", "prompt_sha256")}
    )
    return 0


def c2_counts(root: Path, lang: str) -> dict:
    """The label-free counts of C2: each method's accepts at every grid value taken as the fitted threshold."""
    cfg, table = P.load_config(root), load(root, lang)
    grid = {}
    for g in R.GRID:
        op = round(g + R.MARGIN, 2)
        rep = M.replay(table, D.method_config(cfg, op))
        grid[f"{g:.2f}"] = {
            "operating": op,
            "accepts": {m: M.by_cell(table, rep.accepts[m]) for m in R.METHODS},
            "yield_share": {m: round(M.yield_share(table, rep, m), 6) for m in R.METHODS},
            "blind_accepts": {m: M.blind_accepts(table, rep, m) for m in R.METHODS},
        }
    rep = M.replay(table, D.method_config(cfg, R.GRID[0]))
    out = {
        "lang": lang,
        "sizes": {
            "fit_pairs": R.FIT_PAIRS,
            "check_per_method": R.CHECK_PER_METHOD,
            "tail_block": R.TAIL_N,
            "short_tail_min": R.SHORT_TAIL_MIN,
            "head_two_step_min": R.HEAD_TWO_STEP_MIN,
        },
        "fit_pool": len(
            [p for p in D.fit_pool(table, cfg) if table.rows[p[0]]["split"] == S.SPLIT_FIT]
        ),
        "at_lowest_grid": M.counts(table, rep),
        "by_fitted_threshold": grid,
    }
    L.write_counts(root, f"c2-{lang}", out)
    return out


def cmd_counts(args: argparse.Namespace) -> int:
    out = c2_counts(_root(args), args.lang)
    for g, cell in out["by_fitted_threshold"].items():
        held = {m: cell["accepts"][m][S.SPLIT_HELD] for m in R.METHODS}
        _print(f"C2-{args.lang}-THRESHOLD-{g}", {"held": held, "yield_share": cell["yield_share"]})
    return 0


def cmd_c1(args: argparse.Namespace) -> int:
    """The guard half of the card's C1 audit on the table's own names: no model, counts only."""
    from attrkey import guards as G

    root = _root(args)
    table = load(root, args.lang)
    out = {
        "lang": args.lang,
        "wordlist_sha256": G.WORDLIST_SHA,
        "rows": G.c1_audit((r["name"] for r in table.rows.values()), args.lang),
        "keys": G.c1_audit((k["name"] for k in table.keys.values()), "en"),
    }
    differing = sum(cell["differing"] for side in ("rows", "keys") for cell in out[side].values())
    out["differing"] = differing
    L.write_counts(root, f"c1-{args.lang}", out)
    for side in ("rows", "keys"):
        for transform, cell in out[side].items():
            print(
                f"C1-{args.lang}-{side}-{transform} changed={cell['changed']} differing={cell['differing']}"
            )
    print(
        f"C1-{args.lang}-GUARDS verdict={'PASS' if differing == 0 else 'FAIL'} differing={differing}"
    )
    return 0 if differing == 0 else 1


def cmd_draw(args: argparse.Namespace) -> int:
    root = _root(args)
    if args.stage == "fit":
        stamp = D.draw_fit(root, args.lang)
    elif args.stage == "check":
        stamp = D.draw_check(root, args.lang)
    elif args.stage == "guardcheck":
        stamp = D.draw_guardcheck(root, args.lang)
    else:
        if not args.method:
            raise D.DrawRefused("a step's draw names its method (--method)")
        stamp = scorer.draw_step(root, args.lang, args.method, args.stage)
    _print(f"DRAW-{stamp['draw']}", {k: stamp[k] for k in ("n", "n_sample", "sha256")})
    return 0


def cmd_fit(args: argparse.Namespace) -> int:
    out = scorer.fit(_root(args), args.lang)
    _print(f"FIT-{args.lang}", {k: out[k] for k in ("pairs", "counted", "threshold", "operating")})
    return 0


def cmd_freeze(args: argparse.Namespace) -> int:
    out = scorer.freeze(_root(args), args.lang)
    keep = (
        "order",
        "skipped",
        "out",
        "held_tail",
        "held_head",
        "yield_share",
        "operating",
        "sha256",
    )
    _print(f"FROZEN-{args.lang}", {k: out[k] for k in keep})
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    for line in scorer.lines(scorer.score(_root(args), args.lang)):
        print(line)
    return 0


def cmd_sim(args: argparse.Namespace) -> int:
    print(
        f"SIM-SIZES tail_block={R.TAIL_N} short_tail_min={R.SHORT_TAIL_MIN} head_two_step_min={R.HEAD_TWO_STEP_MIN}"
    )
    print(f"SIM-GUARD need_of_40={R.guard_need(40)} need_of_80={R.guard_need(80)}")
    cases = (
        ("KNOWN-BETTER", {"p": 0.0005, "catch": 0.97, "false_alarm": 0.0005}),
        ("WRONG-1-IN-1000", {"p": 0.001, "catch": 0.97}),
        ("WRONG-3-IN-1000", {"p": 0.003, "catch": 0.97}),
        ("WRONG-1-IN-100-CATCH-097", {"p": 0.01, "catch": 0.97}),
        ("WRONG-1-IN-100-CATCH-094", {"p": 0.01, "catch": 0.94}),
        ("WRONG-1-IN-100-CATCH-090", {"p": 0.01, "catch": 0.90}),
    )
    for head in (0, 150):
        for name, kw in cases:
            r = sim.step(**kw, head=head)
            print(
                f"SIM-{name}-head{head} pass={r['PASS']:.3f} fail={r['FAIL']:.3f} no_reading={r['NO_READING']:.3f} "
                f"topup={r['TOPUP']:.3f}"
            )
    return 0


def cmd_dryrun(args: argparse.Namespace) -> int:
    from attrkey import dryrun

    return dryrun.run(_root(args), rows=args.rows)


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="attrkey", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="command", required=True)

    def add(name: str, fn, *, lang: bool = True) -> argparse.ArgumentParser:
        p = sub.add_parser(name)
        p.add_argument("--root", required=True, help="the run root")
        if lang:
            p.add_argument("--lang", required=True, choices=S.LANGS)
        p.set_defaults(fn=fn)
        return p

    p = add("init", cmd_init, lang=False)
    p.add_argument("--seed", required=True)
    for name in ("mass-min", "gap", "pack-confidence", "cosine-floor", "cosine-arm"):
        p.add_argument(f"--{name}", required=True, type=float)
    p.add_argument("--pack-cap", nargs="*", default=None, metavar="LANG=ROWS")
    p.add_argument("--langs", nargs="+", default=list(S.LANGS), choices=S.LANGS)
    add("packcap", cmd_packcap, lang=False).add_argument("cap", nargs="+", metavar="LANG=ROWS")
    for name, fn in (("extract", cmd_extract), ("snapshot", cmd_snapshot)):
        p = add(name, fn, lang=False)
        p.add_argument("--expect-db", required=True)
        if name == "snapshot":
            p.add_argument("--name", default="post")
    p = add("leg", cmd_leg)
    p.add_argument("leg", choices=L.LEGS)
    p.add_argument("--adapter", default="refuse", choices=("refuse", "live"))
    p.add_argument("--width", type=int, default=None)
    p.add_argument(
        "--restart",
        action="store_true",
        help="void what the leg recorded under another engine build",
    )
    p.add_argument(
        "--allow-fallback-cap",
        action="store_true",
        help="run although the dispatcher did not give the engine's cap (the cap is then a fallback)",
    )
    add("assemble", cmd_assemble).add_argument("--no-pack", action="store_true")
    add("counts", cmd_counts)
    add("c1", cmd_c1)
    p = add("draw", cmd_draw)
    p.add_argument("stage", choices=S.STAGES)
    p.add_argument("--method", choices=R.METHODS, default=None)
    add("fit", cmd_fit)
    add("freeze", cmd_freeze)
    add("score", cmd_score)
    sub.add_parser("sim").set_defaults(fn=cmd_sim)
    p = add("dryrun", cmd_dryrun, lang=False)
    p.add_argument("--rows", type=int, default=4000)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return int(args.fn(args))
    except REFUSALS as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return L.EXIT_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
