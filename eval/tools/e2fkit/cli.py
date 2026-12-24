"""`python -m e2fkit <step>`: the steps of the E2f two-read label round (CARD-E2F r2). Counts, shas, booleans and
paths on stdout; never a text, an id or (before the fold) a rate. Exit codes: 0 done / GO, 2 usage, 3 an instrument
STOP (a canary lane VOID after its repair, canary agreement under 0.80), 4 refused, 5 owed (stage-owed first)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import meter, stage
from .common import (
    AGENT,
    AGENT_FORK,
    AGENT_MODEL,
    CARD_REL,
    REPO,
    Refused,
    door,
    local_only,
    pin_problems,
    pin_values,
    round_audit,
    sha_file,
)

OK, STOP, REFUSED, OWED = 0, 3, 4, 5


def _say(lines: list[str]) -> None:
    print("\n".join(lines))


def cmd_check(a: argparse.Namespace) -> int:
    vals = pin_values(Path(a.run))
    _say([f"PIN {k} sha256 {v}" for k, v in vals.items()])
    card = REPO / CARD_REL
    if card.is_file():
        bad = pin_problems(card.read_text(encoding="utf-8"), Path(a.run))
        _say([f"E2F CHECK card {CARD_REL}: {len(bad)} problems", *bad])
        return STOP if bad else OK
    print(f"E2F CHECK card {CARD_REL}: absent")
    return STOP


def cmd_verify_installed(a: argparse.Namespace) -> int:
    inst = Path(a.agents_dir) / f"{AGENT}.md"
    problems: list[str] = []
    if not inst.is_file():
        problems.append(f"{AGENT}: not installed")
    elif sha_file(inst) != sha_file(AGENT_FORK):
        problems.append(f"{AGENT}: installed bytes differ from the kit's fork file")
    if not problems:
        ra = round_audit()
        try:
            rec = ra.check_installed(
                Path(a.agents_dir), [AGENT], Path(a.run).resolve() / "local-only"
            )
        except ra.AuditError as exc:
            problems.append(str(exc))
        else:
            problems += [
                f"{t}: model {r['model']}" for t, r in rec.items() if r["model"] != AGENT_MODEL
            ]
    _say([f"E2F VERIFY-INSTALLED {AGENT}: {len(problems)} problems", *problems])
    return STOP if problems else OK


def _kit_state(a: argparse.Namespace) -> tuple[stage.Kit, stage.State]:
    run = Path(a.run)
    kit = stage.load_kit(run)
    return kit, stage.collect(run, kit, audited=not getattr(a, "rehearsal_unaudited", False))


def cmd_stage_canary(a: argparse.Namespace) -> int:
    run = Path(a.run)
    door(run, a.tag)
    kit = stage.load_kit(run)
    _say(stage.dispatch_lines(stage.stage_canary(run, kit)))
    return OK


def cmd_stage_main(a: argparse.Namespace) -> int:
    run = Path(a.run)
    door(run, a.tag)
    kit, st = _kit_state(a)
    _say(stage.dispatch_lines(stage.stage_main(run, kit, st)))
    return OK


def cmd_stage_owed(a: argparse.Namespace) -> int:
    run = Path(a.run)
    door(run, a.tag)
    kit, st = _kit_state(a)
    phase = "main" if st.canary_go else "canary"
    for rec in stage.stage_owed(run, kit, st, phase):
        print(
            f"E2F STAGED wave {rec['wave']} role {rec['role']} shards {len(rec['shards'])} records "
            f"{sum(s['records'] for s in rec['shards'])}"
        )
        _say(stage.dispatch_lines(rec))
    print(
        "E2F NOTE run `meter` (information) before dispatching a repair lane or third reads (card section 6 step 5)"
    )
    return OK


def cmd_status(a: argparse.Namespace) -> int:
    kit, st = _kit_state(a)
    phase = "main" if st.canary_go else "canary"
    o = stage.owed(st, phase)
    roles: dict[str, int] = {}
    for e in st.reg.values():
        roles[e["role"]] = roles.get(e["role"], 0) + 1
    _say(
        [
            f"E2F STATUS phase {phase}; kit records {len(kit.registry)} in {kit.shards} lanes a read; shards staged "
            f"{json.dumps(dict(sorted(roles.items())))}",
            f"E2F STATUS pending {len(o.pending)} (dispatch / audit), unclean {len(o.unclean)} (re-dispatch the same prompt)",
            f"E2F STATUS owed: first reads staged {not o.stage_first}; re-issues {len(o.reissue)} shards; adjudications "
            f"{len(o.adjudicate)} controls; repairs {len(o.repair)} lanes; third reads {len(o.third)} records",
            f"E2F STATUS lanes VOID after repair {len(o.void_after_repair)}; ready "
            f"{'for the canary check' if phase == 'canary' else 'for the fold'}: {o.ready}",
        ]
    )
    return OK if o.ready else OWED


def cmd_canary_check(a: argparse.Namespace) -> int:
    kit, st = _kit_state(a)
    del kit
    rec = stage.canary_check(Path(a.run), st)
    _say(
        [
            f"E2F CANARY lane 0 VOID after its repair: read 1 {rec['lane0_void_after_repair']['1']}, read 2 "
            f"{rec['lane0_void_after_repair']['2']} (repaired: read 1 {rec['lane0_repaired']['1']}, read 2 "
            f"{rec['lane0_repaired']['2']})",
            f"E2F CANARY two-read target agreement on lane 0 >= 0.80: {rec['agreement_at_least_0.80']}",
            "E2F CANARY GO: stage-main (run `meter` first, information)"
            if rec["go"]
            else "E2F CANARY STOP: the verdict is FAIL (a lane VOID after its repair) or agreement under 0.80 (back to the "
            "controller); no further label is bought",
        ]
    )
    return OK if rec["go"] else STOP


def cmd_fold(a: argparse.Namespace) -> int:
    kit, st = _kit_state(a)
    o = stage.owed(st, "main")
    if not st.canary_go or not o.ready:
        raise Refused("the round still owes reads (status): no partial fold while a read is owed")
    res = stage.fold_result(st)
    u_out = local_only(Path(a.u_clean_out))
    clean = res.pop("clean_ids_local_only")
    out = Path(a.out)
    for p, text in (
        (out, json.dumps(res, indent=1, sort_keys=True) + "\n"),
        (u_out, json.dumps(clean) + "\n"),
    ):
        if p.exists():
            raise Refused(f"{p} exists: the fold is written once")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    print(
        json.dumps(
            {
                k: res[k]
                for k in (
                    "verdict",
                    "fail_causes",
                    "U_clean",
                    "U_contaminated",
                    "U_unresolved",
                    "target_agreement",
                    "third_reads",
                    "excluded_controls",
                )
            },
            sort_keys=True,
        )
    )
    return OK


def cmd_meter(a: argparse.Namespace) -> int:
    run = Path(a.run)
    kit = stage.load_kit(run)
    _say(
        meter.report(
            run,
            kit,
            [Path(t) for t in a.transcripts or []],
            approved=a.approved,
            ruling=a.ruling,
            waived_by=a.waived_by,
        )
    )
    return OK


def cmd_audit_mark(a: argparse.Namespace) -> int:
    print(json.dumps(stage.mark(Path(a.run), a.shard), sort_keys=True))
    return OK


def cmd_audit(a: argparse.Namespace) -> int:
    rc, summary = stage.audit(Path(a.run), a.shard, [Path(t) for t in a.transcripts])
    print(json.dumps(summary, sort_keys=True))
    return OK if rc == 0 else STOP


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m e2fkit", description=(__doc__ or "").splitlines()[0]
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name: str, fn, *, tag: bool = False) -> argparse.ArgumentParser:  # noqa: ANN001
        p = sub.add_parser(name)
        p.add_argument(
            "--run", required=True, help="the run root (its kit build under local-only/kit*)"
        )
        if tag:
            p.add_argument(
                "--tag", default=None, help="the PREREG tag (EVAL.14); a rehearsal root needs none"
            )
        p.set_defaults(fn=fn)
        return p

    add("check", cmd_check)
    add("verify-installed", cmd_verify_installed).add_argument("--agents-dir", required=True)
    add("stage-canary", cmd_stage_canary, tag=True)
    add("stage-main", cmd_stage_main, tag=True)
    add("stage-owed", cmd_stage_owed, tag=True)
    add("status", cmd_status)
    add("canary-check", cmd_canary_check)
    f = add("fold", cmd_fold)
    f.add_argument("--out", required=True)
    f.add_argument("--u-clean-out", required=True)
    m = add("meter", cmd_meter)
    m.add_argument("--transcripts", action="append")
    m.add_argument("--approved", type=int, required=True)
    m.add_argument("--ruling", required=True)
    m.add_argument("--waived-by", required=True)
    add("audit-mark", cmd_audit_mark).add_argument("--shard", required=True)
    au = add("audit", cmd_audit)
    au.add_argument("--shard", required=True)
    au.add_argument("--transcripts", action="append", required=True)
    a = ap.parse_args(argv)
    try:
        return int(a.fn(a))
    except Refused as exc:
        print(f"E2F REFUSED: {exc}", file=sys.stderr)
        return REFUSED
