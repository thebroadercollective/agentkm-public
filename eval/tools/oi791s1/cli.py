"""`python -m oi791s1 <step>`: the steps of the S1 run kit. Counts, shas and paths on stdout; never a text.
Exit codes: 0 done, 2 usage, 3 a gate or a check says STOP, 4 refused."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from . import author, fold, gates, labels, meter, pins, seedq, sets, stagekit
from .pins import Refused

OK, STOP, REFUSED = 0, 3, 4


def _say(lines: list[str]) -> None:
    print("\n".join(lines))


def cmd_pins(a: argparse.Namespace) -> int:
    problems = pins.check_pins()
    _say([f"S1 PINS {len(pins.PINS)} pinned files, {len(problems)} problems", *problems])
    print(f"S1 KIT sha256 {pins.kit_sha()}")
    return STOP if problems else OK


def cmd_arm_reads(a: argparse.Namespace) -> int:
    from d3cap.common import read_only_engine

    out = pins.local_only(Path(a.out))
    if out.exists():
        raise Refused(f"{out.name} exists: the arm reads are taken once")
    rows = pins.read_jsonl(Path(a.capture))
    url = os.environ.get(a.dsn_env)
    if not url:
        raise Refused(f"the environment does not hold {a.dsn_env}")
    got: list[dict[str, Any]] = []
    eng = read_only_engine(url)
    with eng.connect() as conn:
        for r in rows:
            if r["outcome"] == "error":
                continue
            got.append(sets.arm_read(conn, r, a.expect_db))
    pins.excl_write(out, pins.dump_jsonl(got))
    print(
        f"S1 ARM-READS questions {len(got)} of {len(rows)} | B passages {sum(len(g['B']) for g in got)} | B+ passages "
        f"{sum(len(g['B+']) for g in got)} | blocks fetched {sum(len(g['blocks']) for g in got)} | sha256 {pins.sha_file(out)}"
    )
    return OK


def cmd_sets(a: argparse.Namespace) -> int:
    paths = {
        "pack": a.pack,
        "capture": a.capture,
        "k_capture": a.k_capture,
        "arm_reads": a.arm_reads,
    }
    data = {k: pins.read_jsonl(Path(v)) for k, v in paths.items()}
    built = sets.build(data["pack"], data["capture"], data["k_capture"], data["arm_reads"])
    res = sets.write(Path(a.out), built, {k: pins.sha_file(v) for k, v in paths.items()})
    _say(built["lines"])
    print(f"S1 SET MANIFEST {res['manifest']} sha256 {res['manifest_sha256']}")
    return OK


def cmd_gates(a: argparse.Namespace) -> int:
    if a.reps != 4000:
        raise Refused("a gate reads the simulation at the registered 4,000 replicates")
    dirs = [Path(d).resolve() for d in a.sets]
    mans = [json.loads((d / "set-manifest.json").read_text(encoding="utf-8")) for d in dirs]
    vols = []
    for d, man in zip(dirs, mans, strict=True):
        if pins.sha_file(d / "set-volumes.json") != man["volumes_sha256"]:
            raise Refused(f"{d.name}: set-volumes.json is not the manifest's")
        vols.append(json.loads((d / "set-volumes.json").read_text(encoding="utf-8")))
    scopes = gates.check_scopes([[p["scope"] for p in man["pairs"]] for man in mans])
    shas = [pins.sha_file(d / "set-manifest.json") for d in dirs]
    blocks = {man["pairs"][0]["scope"]: sha for man, sha in zip(mans[1:], shas[1:], strict=True)}
    before = gates.earlier_blocks(
        dirs[0], blocks
    )  # before anything runs: a later block holds every earlier one
    last = dirs[-1]
    if len(dirs) == 1:
        vol_p, volumes = last / "set-volumes.json", vols[0]
    else:
        volumes = gates.merge_volumes(vols)
        vol_p = last / "cumulative-volumes.json"
        body = json.dumps(volumes, sort_keys=True)
        if not vol_p.exists():
            pins.excl_write(vol_p, body)
        elif (
            vol_p.read_text(encoding="utf-8") != body
        ):  # a re-run after a stopped simulation reuses the same file
            raise Refused("cumulative-volumes.json exists and holds other volumes")
    carry_out = gates.run_carry(vol_p)
    sim_p = (
        Path(a.sim_from)
        if a.sim_from
        else gates.run_simulation(vol_p, Path(a.sim_out), a.reps, a.processes)
    )
    sim = gates.read_simulation(sim_p, vol_p)
    card_sim = pins.pinned(f"{pins.CARD_REL}/probes/c4-sim.out").read_text(encoding="utf-8")
    audits = [(d.name, man["audit"]) for d, man in zip(dirs, mans, strict=True)]
    accept = gates.parse_accept_volume(a.accept_volume) if a.accept_volume else None
    res = gates.all_gates(audits, volumes, carry_out, sim, card_sim, scopes, accept)
    text = "\n".join(
        [
            gates.GATES_HEAD
            + " ".join(f"{d.name} sha256 {sha}" for d, sha in zip(dirs, shas, strict=True)),
            f"S1 GATES volumes sha256 {pins.sha_file(vol_p)} | simulation output sha256 {pins.sha_file(sim_p)} "
            f"(4,000 replicates, run on these volumes: {gates.SIM_SIDECAR})",
            "S1 GATES blocks gated before on these planned sets: " + (" | ".join(before) or "none"),
            *res["lines"],
        ]
    )
    pins.excl_write(last / "gates.txt", text + "\n")
    pins.excl_write(last / "carry.out", carry_out)
    if res["verdict"] == "PASS":
        gates.record_gated(dirs[0], blocks)
    print(text)
    return OK if res["verdict"] == "PASS" else STOP


def cmd_verify_installed(a: argparse.Namespace) -> int:
    problems = stagekit.verify_installed(Path(a.agents_dir), Path(a.run))
    _say([f"S1 AGENTS {len(pins.AGENTS)} types checked, {len(problems)} problems", *problems])
    return STOP if problems else OK


def cmd_audit_mark(a: argparse.Namespace) -> int:
    for sid in a.shard:
        rec = stagekit.mark(Path(a.run), sid)
        print(f"S1 AUDIT-MARK shard {sid} marked ({rec['shards']} shard): dispatch it now")
    return OK


def cmd_audit(a: argparse.Namespace) -> int:
    rc = OK
    for sid in a.shard:
        code, summary = stagekit.audit(Path(a.run), sid, [Path(t) for t in a.transcripts])
        print(f"S1 AUDIT shard {sid} " + json.dumps(summary, sort_keys=True))
        rc = rc or (STOP if code else OK)
    return rc


def cmd_void(a: argparse.Namespace) -> int:
    stagekit.void_check(Path(a.run), a.shard, a.ruling, a.reason)  # all-or-nothing, before any move
    for sid in a.shard:
        rec = stagekit.void(Path(a.run), sid, a.ruling, a.reason)
        print(
            f"S1 VOID shard {sid} wave {rec['wave']} seeds {rec['records']} | {rec['ruling']} | output sha256 "
            f"{rec['output_sha256']} moved under local-only/voided/ | its transcript stays billed"
        )
    return OK


def _family(a: argparse.Namespace) -> Any:
    from claimvalue.family import load_family_fn

    return load_family_fn(Path(a.family_map)) if a.family_map else load_family_fn()


def _doc_seeds(run: Path) -> list[dict[str, Any]]:
    man = json.loads((run / "doc-draw-manifest.json").read_text(encoding="utf-8"))
    p = run / "local-only" / "doc-seeds.jsonl"
    if pins.sha_file(p) != man["passages_sha256"]:
        raise Refused("doc-seeds.jsonl is not the draw manifest's")
    return pins.read_jsonl(p)


def _subj_seeds(run: Path) -> list[dict[str, Any]]:
    return pins.read_jsonl(run / "subj-r12" / "local-only" / "seeds.jsonl")


def cmd_doc_seeds(a: argparse.Namespace) -> int:
    from d3cap.common import read_only_engine

    run = pins.run_root(Path(a.run))
    out = pins.local_only(run / "local-only" / "doc-seeds.jsonl")
    if out.exists():
        raise Refused("the DOC seeds are drawn once (the order is pinned)")
    url = os.environ.get(a.dsn_env)
    if not url:
        raise Refused(f"the environment does not hold {a.dsn_env}")
    with read_only_engine(url).connect() as conn:
        got = seedq.draw(conn, a.n_seeds, _family(a), a.expect_db)
    pins.excl_write(out, pins.dump_jsonl(got["seeds"]))
    man = author.doc_draw_manifest(
        got["seeds"],
        pins.sha_file(out),
        {
            "database": a.expect_db,
            "r_candidates_tried": got["tried"],
            "seed_quality": {
                **seedq.thresholds(),
                "outcomes": got["outcomes"],
                "dropped_rows": got["dropped"],
                "rows_by_language": got["rows_by_language"],
            },
        },
    )
    pins.excl_write(
        run / "doc-draw-manifest.json", json.dumps(man, sort_keys=True, indent=1) + "\n"
    )
    print(
        f"S1 DOC-SEEDS seeds {len(got['seeds'])} of {a.n_seeds} asked | candidates tried {got['tried']} of "
        f"{got['candidates']} read | keys sha256 {man['keys_sha256']} | passages sha256 {man['passages_sha256']}"
    )
    print(
        f"S1 DOC-SEEDS quality filter {seedq.RULES_VERSION} | candidates by outcome "
        f"{json.dumps(got['outcomes'], sort_keys=True)} | rows dropped by class "
        f"{json.dumps(got['dropped'], sort_keys=True)}"
    )
    return OK if len(got["seeds"]) == a.n_seeds else STOP


def cmd_doc_stage(a: argparse.Namespace) -> int:
    run = Path(a.run).resolve()
    rec = author.doc_stage(run, _doc_seeds(run), a.count, a.scope, canary=a.canary)
    print(f"S1 DOC-STAGE wave {rec['wave']} seeds {rec['seeds']} shards {len(rec['shards'])}")
    _say(stagekit.dispatch_lines(rec))
    return OK


def _doc_accept(a: argparse.Namespace, run: Path) -> dict[str, Any]:
    return author.doc_accept(run, author.a1().canon_reader(Path(a.derived)), _family(a))


def cmd_doc_accept(a: argparse.Namespace) -> int:
    run = Path(a.run).resolve()
    res = _doc_accept(a, run)
    n = len(res["accepted"])
    print(
        f"S1 DOC-ACCEPT seeds read {res['seeds_read']} | accepted {n} | refusals {json.dumps(res['refusals'])} | quotes "
        f"{json.dumps(res['quotes'])} | shards with no output {res['shards_pending']} | voided shards "
        f"{res['shards_voided']} ({res['seeds_voided']} seeds) | acceptance "
        + (f"{n / res['seeds_read']:.3f}" if res["seeds_read"] else "none")
        + f" (planned {author.ACCEPT}) | seeds still to stage for the planned 130: {author.next_count('DOC', n, 0)}"
    )
    _say(author.language_lines(res))
    _say(seedq.filler_lines(res["by_filler"]))
    return OK


def cmd_subj_seeds(a: argparse.Namespace) -> int:
    _lib, kit = author.r12()
    run = pins.run_root(Path(a.run))
    try:
        return int(
            kit.main(["seeds", "--run-root", str(run / "subj-r12"), "--expect-db", a.expect_db])
        )
    except SystemExit as exc:  # the round-12 kit's own refusals
        raise Refused(str(exc)) from exc


def cmd_subj_stage(a: argparse.Namespace) -> int:
    run = Path(a.run).resolve()
    seeds = _subj_seeds(run)
    rec = author.subj_stage(run, seeds, a.count, a.scope, canary=a.canary)
    print(
        f"S1 SUBJ-STAGE wave {rec['wave']} seeds {rec['seeds']} shards {len(rec['shards'])} | S1 order holds "
        f"{len(author.subj_order(seeds))} P1 English seeds of {len(seeds)} exported"
    )
    _say(stagekit.dispatch_lines(rec))
    return OK


def cmd_subj_accept(a: argparse.Namespace) -> int:
    run = Path(a.run).resolve()
    res = author.subj_accept(run, _subj_seeds(run))
    n = len(res["accepted"])
    print(
        f"S1 SUBJ-ACCEPT seeds read {res['seeds_read']} | accepted {n} | refusals {json.dumps(res['refusals'])} | style "
        f"drops {json.dumps(res['drops'])} | shards with no output {res['shards_pending']} | voided shards "
        f"{res['shards_voided']} ({res['seeds_voided']} seeds) | acceptance "
        + (f"{n / res['seeds_read']:.3f}" if res["seeds_read"] else "none")
        + f" (planned {author.ACCEPT}) | seeds still to stage for the planned 40: {author.next_count('SUBJ', n, 0)}"
    )
    return OK


def cmd_nc_select(a: argparse.Namespace) -> int:
    rows = [r for r in pins.read_jsonl(Path(a.capture)) if (r.get("top_score") or 0) < 0.1]
    if len(rows) != pins.N_NC:
        raise Refused(
            f"{len(rows)} questions of the capture read under 0.1, {pins.N_NC} registered"
        )
    out = pins.local_only(Path(a.out))
    pins.excl_write(
        out, pins.dump_jsonl([{"qid": r["qid"], "question": r["question"]} for r in rows])
    )
    print(f"S1 NC questions {len(rows)} sha256 {pins.sha_file(out)}")
    return OK


def cmd_pack_freeze(a: argparse.Namespace) -> int:
    run = Path(a.run).resolve()
    doc = _doc_accept(a, run)
    subj = author.subj_accept(run, _subj_seeds(run))
    nc = pins.read_jsonl(Path(a.nc)) if a.nc else []
    pending = doc["shards_pending"] + subj["shards_pending"]
    if pending:
        raise Refused(
            f"{pending} staged author shards have no output: the pack is frozen only when every staged seed was read "
            "(an unread earlier seed would change which questions are the first 130 and 40)"
        )
    planned_p = run / "pack-manifest-planned.json"
    planned = json.loads(planned_p.read_text(encoding="utf-8")) if a.scope != "planned" else None
    rows = author.freeze(doc["accepted"], subj["accepted"], nc, a.scope, planned)
    _say(
        author.language_lines(doc)
    )  # the seed-language mix of the acceptance, seen before anything is frozen
    lo = run / "local-only"
    pins.excl_write(
        pins.local_only(lo / f"doc-accepted-{a.scope}.jsonl"),
        pins.dump_jsonl([q["record"] for q in doc["accepted"]]),
    )
    inputs = {
        "doc_draw_manifest": pins.sha_file(run / "doc-draw-manifest.json"),
        "subj_seeds": pins.sha_file(run / "subj-r12" / "local-only" / "seeds.jsonl"),
        "doc_checklists": pins.sha_file(lo / f"doc-accepted-{a.scope}.jsonl"),
        # the void set is pinned: an un-void after the freeze (record deleted, output moved back) is visible
        **{
            f"void:{sid}": pins.sha_file(run / "void" / f"{sid}.json")
            for sid in stagekit.voided(run)
        },
    }
    res = author.write_pack(run, rows, a.scope, inputs)
    print("S1 PACK FREEZE " + json.dumps(res, sort_keys=True))
    return OK


def _label_inputs(a: argparse.Namespace) -> tuple[Path, list[dict[str, Any]], dict[str, list[str]]]:
    run = Path(a.run).resolve()
    labels.require_tag(a.prereg_tag)  # before any file of the round is opened
    items, docs = labels.load_sets([Path(d) for d in a.sets])
    planned_dirs = {Path(d).resolve() for d in a.sets}
    for d in list(planned_dirs):
        man = json.loads((d / "set-manifest.json").read_text(encoding="utf-8"))
        if {p["scope"] for p in man["pairs"]} != {"planned"}:
            planned_dirs.discard(
                d
            )  # a block's manifests are frozen after the tag (card stage 5: no new tag)
    pinned = [
        run / "pack-manifest-planned.json",
        *sorted(d / "set-manifest.json" for d in planned_dirs),
    ]
    labels.require_tag(a.prereg_tag, pinned)
    return run, items, docs


def _gated_shas(a: argparse.Namespace) -> list[str]:
    """A staging step: refuses unless the stage-2 gates passed on exactly these sets; returns their manifests' sha256
    (each reader stage record names them, for the meter)."""
    g = gates.require_passing([Path(d) for d in a.sets])
    print(f"S1 GATES passing record {g} sha256 {pins.sha_file(g)}")
    return labels.set_shas([Path(d) for d in a.sets])


def cmd_stage_reads(a: argparse.Namespace) -> int:
    run, items, docs = _label_inputs(a)
    shas = _gated_shas(a)
    if a.budget_kb is not None and a.select != "canary":
        raise Refused("--budget-kb is for a reader canary only (--select canary)")
    budget = a.budget_kb * 1000 if a.budget_kb is not None else labels.SB.BYTE_BUDGET
    recs = labels.stage_reads(run, items, docs, a.select, shas, budget)
    if recs and "canary_select" in recs[0]:
        c = recs[0]["canary_select"]
        print(
            f"S1 CANARY parity budget {budget:,} | questions {json.dumps(c['by_stratum'], sort_keys=True)} | shards a "
            f"slot {c['lanes']} of about {c['per_shard']:,.0f} bytes | the main read's shard {c['target']:,.0f} bytes "
            f"({c['per_shard'] / c['target']:.2f}; parity {labels.CANARY_PARITY})"
        )
    for rec in recs:
        print(
            f"S1 STAGE-READS wave {rec['wave']} slot {rec['slot']} scope {rec['scope']} pairs {rec['pairs']} planted "
            f"{rec['planted']} shards {len(rec['shards'])} text volume "
            f"{sum(s['text_tokens'] for s in rec['shards']) / 1e6:.3f}M tokens"
        )
        _say(stagekit.dispatch_lines(rec))
    return OK


def _owed_line(need: dict[str, Any]) -> str:
    return (
        f"S1 OWED shards awaited {len(need['awaiting'])} | reads to re-issue "
        f"{sum(len(v) for v in need['reissue'].values())} | third reads {len(need['third'])} | pairs never staged "
        f"{len(need['unstaged'])} | complete {need['complete']} | NOT owed, a repair to ask first: lanes under the "
        f"planted floor {len(need['under_floor'])}"
    )


def cmd_status(a: argparse.Namespace) -> int:
    run, items, _docs = _label_inputs(a)
    col = fold.collect(run)
    for sid, ln in sorted(col["lanes"].items()):
        state = "awaited" if ln["pending"] else ("superseded" if ln["superseded"] else "read")
        extra = (
            ""
            if ln["pending"]
            else f" graded {ln['counts']['graded']} of {ln['counts']['records wanted']} planted caught {ln['caught']} of {ln['planted']}"
        )
        print(f"S1 LANE {sid} slot {ln['slot']} issue {ln['issue']} {state}{extra}")
    print(_owed_line(fold.owed(col, [(i["qid"], i["pid"]) for i in items])))
    return OK


def cmd_stage_owed(a: argparse.Namespace) -> int:
    run, items, docs = _label_inputs(a)
    shas = _gated_shas(a)
    col = fold.collect(run)
    recs = (
        fold.stage_rescue(run, items, docs, col, shas)
        if a.rescue
        else fold.stage_owed(run, items, docs, col, shas)
    )
    for rec in recs:
        print(
            f"S1 STAGE-OWED wave {rec['wave']} slot {rec['slot']} issue {rec['issue']} pairs {rec['pairs']} shards "
            f"{len(rec['shards'])}"
            + (f" rescue of {rec['rescue_of']}" if rec.get("rescue_of") else "")
        )
        _say(stagekit.dispatch_lines(rec))
    if not recs:
        print("S1 STAGE-OWED nothing is owed")
    return OK


def cmd_canary(a: argparse.Namespace) -> int:
    run, items, _docs = _label_inputs(a)
    keep = set(
        labels.canary_staged_qids(run)
    )  # the parity canary may hold more than the first 6 + 6
    if not keep:
        raise Refused("no reader-canary wave is staged")
    mine = [i for i in items if i["qid"] in keep]
    folded = fold.fold(mine, fold.collect(run), quote_audited=a.quote_audited)
    lines = [*folded["lines"], *fold.canary_lines(mine, folded)]
    pins.excl_write(run / "canary.txt", "\n".join(lines) + "\n")
    _say(lines)
    return STOP if any("STOP" in ln for ln in lines) else OK


def cmd_score(a: argparse.Namespace) -> int:
    run, items, _docs = _label_inputs(a)
    mans = [json.loads((Path(d) / "set-manifest.json").read_text(encoding="utf-8")) for d in a.sets]
    folded = fold.fold(items, fold.collect(run), quote_audited=a.quote_audited)
    res = fold.score(run, items, folded, mans, mode=a.mode)
    print(res["text"], end="")
    return OK


def cmd_meter(a: argparse.Namespace) -> int:
    dirs = [Path(d) for d in a.sets or ()]
    items = labels.load_sets(dirs)[0] if dirs else None
    scopes_of = [
        sorted(
            {
                p["scope"]
                for p in json.loads((d / "set-manifest.json").read_text(encoding="utf-8"))["pairs"]
            }
        )
        for d in dirs
    ]
    res = meter.report(
        Path(a.run),
        [Path(t) for t in a.transcripts],
        a.approved,
        a.ruling,
        tuple(a.scope),
        items,
        labels.set_shas(dirs),
        scopes_of,
        meter.gate_records(dirs),
        carry=meter.card_carry(),  # THE CARRY: read from the pinned card on every call, never an argument
    )
    _say(res["lines"])
    return STOP if res["stop"] else OK


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="oi791s1", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("pins", help="check every pinned file and print the kit sha256")
    s.set_defaults(fn=cmd_pins)
    s = sub.add_parser("arm-reads", help="B and B+ on a read-only session, once (no model call)")
    s.add_argument("--capture", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--expect-db", required=True)
    s.add_argument(
        "--dsn-env", required=True, help="the NAME of the environment variable holding the DSN"
    )
    s.set_defaults(fn=cmd_arm_reads)
    s = sub.add_parser("sets", help="the final set builder and the item audit (pure)")
    for name in ("pack", "capture", "k-capture", "arm-reads", "out"):
        s.add_argument(f"--{name}", required=True)
    s.set_defaults(fn=cmd_sets)
    s = sub.add_parser("gates", help="the four stage-2 gates on a frozen set directory")
    s.add_argument(
        "--sets",
        nargs="+",
        required=True,
        help="the planned set directory, then each block's (a block is gated on the cumulative volumes)",
    )
    s.add_argument("--sim-out", help="a FRESH directory for the simulation run")
    s.add_argument(
        "--sim-from", help="an existing c4-sim.out of these volumes (instead of running it)"
    )
    s.add_argument("--reps", type=int, default=4000)
    s.add_argument("--processes", type=int, default=14)
    s.add_argument(
        "--accept-volume",
        help="RULING:PAIRS: a controller ruling accepting a volume over the gate, on exactly these pairs (e.g. "
        "D-1020:3947); the STOP stays printed",
    )
    s.set_defaults(fn=cmd_gates)

    def add(
        name: str, fn: Any, helptext: str, *args: str, run: bool = True
    ) -> argparse.ArgumentParser:
        s = sub.add_parser(name, help=helptext)
        if run:
            s.add_argument(
                "--run", required=True, help="the run root (text only under its local-only/)"
            )
        for arg in args:
            s.add_argument(f"--{arg}", required=True)
        s.set_defaults(fn=fn)
        return s

    add(
        "verify-installed",
        cmd_verify_installed,
        "the three installed agent types against the kit's forks",
        "agents-dir",
    )
    s = add("audit-mark", cmd_audit_mark, "mark shards before their dispatch (round_audit)")
    s.add_argument("--shard", nargs="+", required=True)
    s = add(
        "void",
        cmd_void,
        "VOID author shards' outputs by a ruling (moved under local-only/voided/, recorded in void/; still billed)",
        "ruling",
    )
    s.add_argument(
        "--reason",
        required=True,
        help="one line, NO corpus text: the record is committed outside local-only/ (LANE.09)",
    )
    s.add_argument("--shard", nargs="+", required=True)
    s = add("audit", cmd_audit, "audit shards' transcripts after their dispatch (round_audit)")
    s.add_argument("--shard", nargs="+", required=True)
    s.add_argument("--transcripts", nargs="+", required=True)
    s = add(
        "doc-seeds",
        cmd_doc_seeds,
        "draw the DOC seeds once, read-only, through the seed-quality filter (seedq; no model call)",
        "expect-db",
        "dsn-env",
    )
    s.add_argument(
        "--n-seeds",
        type=int,
        default=420,
        help="covers 250 questions at the planning acceptance, with a margin",
    )
    s.add_argument("--family-map")
    s = add("doc-stage", cmd_doc_stage, "stage the next N DOC seeds for the authors")
    s.add_argument("--count", type=int, required=True)
    s.add_argument("--scope", choices=sets.SCOPES, default="planned")
    s.add_argument(
        "--canary", action="store_true", help="the author canary's wave (the meter's canary m)"
    )
    s = add("doc-accept", cmd_doc_accept, "counts of the DOC acceptance so far", "derived")
    s.add_argument("--family-map")
    add(
        "subj-seeds",
        cmd_subj_seeds,
        "the round-12 kit's seeds step on a new run root (read-only)",
        "expect-db",
    )
    s = add(
        "subj-stage", cmd_subj_stage, "stage the next N SUBJ seeds of S1's order for the authors"
    )
    s.add_argument("--count", type=int, required=True)
    s.add_argument("--scope", choices=sets.SCOPES, default="planned")
    s.add_argument(
        "--canary", action="store_true", help="the author canary's wave (the meter's canary m)"
    )
    add("subj-accept", cmd_subj_accept, "counts of the SUBJ acceptance so far")
    add(
        "nc-select",
        cmd_nc_select,
        "the six likely-not-covered questions of a capture",
        "capture",
        "out",
        run=False,
    )
    s = add(
        "pack-freeze",
        cmd_pack_freeze,
        "freeze the pack of one scope and write its manifest",
        "derived",
    )
    s.add_argument("--scope", choices=sets.SCOPES, default="planned")
    s.add_argument("--nc", help="the six NC questions (local-only JSONL), for the planned scope")
    s.add_argument("--family-map")
    for name, fn, helptext in (
        (
            "stage-reads",
            cmd_stage_reads,
            "stage both reads of the canary questions or of every unstaged pair",
        ),
        ("status", cmd_status, "lanes read and what the round still owes (counts)"),
        (
            "stage-owed",
            cmd_stage_owed,
            "stage re-issues and third reads (or, with --rescue, the repair)",
        ),
        ("canary", cmd_canary, "fold the label canary and print its lines (no set mark)"),
        ("score", cmd_score, "fold every pair and score once through the pinned rule"),
    ):
        s = add(name, fn, helptext, "prereg-tag")
        s.add_argument("--sets", nargs="+", required=True, help="frozen set directories")
        if name == "stage-reads":
            s.add_argument("--select", choices=("canary", "all"), required=True)
            s.add_argument(
                "--budget-kb",
                type=int,
                help="a reader canary at another shard budget (kB; e.g. 160): its questions are the next not yet in a "
                "canary, its shards cut at the main read's shard size at that budget (the default is the kit's)",
            )
        if name in ("canary", "score"):
            s.add_argument(
                "--quote-audited",
                nargs="*",
                default=[],
                help="lanes whose transcripts were audited",
            )
        if name == "stage-owed":
            s.add_argument(
                "--rescue",
                action="store_true",
                help="THE REPAIR of a kit_ok guard instead: re-read each lane under the planted floor (outside the approval)",
            )
        if name == "score":
            s.add_argument("--mode", choices=fold.SCORINGS, required=True)
    s = add(
        "meter",
        cmd_meter,
        "the spend stop rule: billed so far, m, the projection against the approved total",
    )
    s.add_argument("--transcripts", nargs="+", required=True)
    s.add_argument(
        "--approved", type=int, required=True, help="the approved total in billed tokens"
    )
    s.add_argument("--ruling", required=True, help="the owner ruling that approved it")
    s.add_argument("--scope", nargs="+", default=["planned"], choices=sets.METER_SCOPES)
    s.add_argument(
        "--sets",
        nargs="+",
        help="the frozen set directories: the readers' remaining text is counted from them (required once a reader "
        "shard of a metered scope is staged; without them the card's stand-in plan, or a block's with-block "
        "stand-in, is used and the line says so; refused unless they are the sets every staged reader wave of the "
        "metered scopes was cut from, they hold items of every metered scope, and a metered block's directory is "
        "the one its passing gate recorded in the planned directory given)",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    if a.cmd == "gates" and bool(a.sim_out) == bool(a.sim_from):
        print("gates: give exactly one of --sim-out and --sim-from", file=sys.stderr)
        return 2
    try:
        return int(a.fn(a))
    except Refused as exc:
        print(f"S1 REFUSED {exc}", file=sys.stderr)
        return REFUSED
    except FileExistsError as exc:
        print(
            f"S1 REFUSED {Path(str(exc.filename)).name} exists: a frozen file is never re-cut",
            file=sys.stderr,
        )
        return REFUSED
