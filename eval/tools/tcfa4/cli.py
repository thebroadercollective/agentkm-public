"""The TC-FA-4 runline. ``python -m tcfa4.cli <command>`` with ``PYTHONPATH=src:eval/tools``.

Commands:

* ``arms-check --arms FILE``                      the zero-cost arm checks (renders, shas, toml diffs);
* ``audit --gold-root D --fa-pack F [--slice-root D]``   counts per leg (C2), refused on a hash or count mismatch;
* ``cost [--with-slice] [--arms A,B,A0] --rate NAME=CALLS_PER_MIN ...``   the computed model-call cost;
* ``run --arms FILE --arm X --run N --out ROOT --go RULING --expect-root R --expect-thinking S --adapter live|stub``
  one arm-run over the legs (the process must BE the arm: ``KM_TOML`` = the arm's km.toml). ``--adapter stub`` is the
  zero-cost rehearsal (no network); ``--rehearse`` runs one item per leg; ``--adapter live`` needs ``--go`` and
  ``KM_DISPATCH_URL``;
* ``score --runs-root ROOT --card ab|a0 --gold-root D --fa-pack F [--slice-root D] --out FILE``   the verdict from
  the four run files of the card (ab: A1 A2 B1 B2; a0: A01 A02 A1 A2). Writes a text-free verdict JSON and the
  per-item tallies under ``ROOT/local-only/``.

Every run file is ``ROOT/local-only/<arm><run>.jsonl`` (text-bearing predictions) and ``ROOT/<arm><run>.run.json``
(text-free: identity per leg, ledger, voids, error counts, the arm stamp, the adapter kind in the header, EVAL.25).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from km.common.jsonl import jsonl_lines
from tcfa4 import arms as arms_mod
from tcfa4 import cost as cost_mod
from tcfa4 import legs as legs_mod
from tcfa4 import verdict as verdict_mod
from tcfa4.drive import RunSpec, run_arm
from tcfa4.score import Tally, one_to_one_cover, span_recall, tally

PURPOSE = "eval"


class Refused(RuntimeError):
    pass


def _utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _git_head() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _dump(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def _legs(args: argparse.Namespace) -> legs_mod.LegSet:
    return legs_mod.load_legs(
        gold_root=Path(args.gold_root),
        fa_pack=Path(args.fa_pack) if args.fa_pack else None,
        slice_root=Path(args.slice_root) if getattr(args, "slice_root", None) else None,
        expect_fa_sha256=args.expect_fa_sha256,
    )


def cmd_arms_check(args: argparse.Namespace) -> int:
    res = arms_mod.check_arms(arms_mod.load_arms(Path(args.arms)))
    print(json.dumps(res, indent=1, sort_keys=True))
    print(f"ARMS-CHECK problems={len(res['problems'])}")
    return 0 if not res["problems"] else 2


def cmd_audit(args: argparse.Namespace) -> int:
    res = legs_mod.audit(_legs(args))
    for leg, row in res["legs"].items():
        print(f"AUDIT {leg}: " + " ".join(f"{k}={v}" for k, v in row.items()))
    print(f"AUDIT problems={len(res['problems'])} {res['problems']}")
    return 0 if not res["problems"] else 2


def cmd_cost(args: argparse.Namespace) -> int:
    items = {leg: n for leg, (n, _) in legs_mod.SUITE_LEG_COUNTS.items()}
    items["fa"] = legs_mod.FA_PACK_UNITS
    if args.with_slice:
        items["fa_slice"] = 84
    rates = {}
    for r in args.rate or []:
        name, _, val = r.partition("=")
        rates[name] = float(val)
    arms = tuple(a for a in args.arms.split(",") if a)
    plan = cost_mod.plan_cost(items, arms, rates)
    print(cost_mod.render(plan))
    print(f"COST_PER_RUN call_ceiling={sum(items.values()) * cost_mod.CALLS_BOUND_PER_ITEM_RUN}")
    return 0


def _live_seams(cfg: Any) -> tuple[Any, Any]:
    from km.common.llm import LLMClient
    from km.common.serving import served_model_roots

    def factory() -> Any:
        return LLMClient(cfg, purpose=PURPOSE)

    def identity(alias: str) -> list[str]:
        return served_model_roots(alias, base_url=cfg.llm_base_url, api_key=cfg.llm_api_key)

    return factory, identity


def cmd_run(args: argparse.Namespace) -> int:
    from km.common.config import DEFAULT_TOML, load_config

    if args.adapter == "live":  # the live refusals come first: nothing else is read before them
        if not args.go:
            raise Refused("a live run needs --go <the owner ruling that approved the sitting>")
        if args.expect_thinking != "false":
            raise Refused(
                "a live run declares --expect-thinking false (pinned, Fable review): the candidate states thinking off; "
                "the sitting's serve acceptance must also read reasoning_tokens = 0"
            )
        if not os.environ.get("KM_DISPATCH_URL"):
            raise Refused(
                "a live run needs KM_DISPATCH_URL (self-admission at km-dispatch, PLANE.06)"
            )
    arms = arms_mod.load_arms(Path(args.arms))
    if args.arm not in arms:
        raise Refused(f"arm {args.arm!r} is not in {args.arms}")
    arm = arms[args.arm]
    cfg = load_config()
    toml_path = Path(os.environ.get("KM_TOML") or DEFAULT_TOML)
    problems = arms_mod.check_process_arm(arm, cfg.toml, toml_path)
    if problems:
        raise Refused("the process is not the arm: " + "; ".join(problems))
    legs = _legs(args)
    if args.rehearse:
        legs = legs_mod.LegSet(
            units={k: v[:1] for k, v in legs.units.items()}, sources=legs.sources
        )
    items = sum(len(v) for v in legs.units.values())
    ceiling = args.call_ceiling or items * cost_mod.CALLS_BOUND_PER_ITEM_RUN
    spec = RunSpec(
        expect_root=args.expect_root,
        expect_thinking_extract=args.expect_thinking,
        max_calls=ceiling,
        requested_width=args.width,
    )
    if args.adapter == "stub":
        from tcfa4.stub import StubLLM, stub_identity

        def stub_factory() -> Any:
            return StubLLM()

        factory: Any = stub_factory
        identity: Any = stub_identity(args.expect_root)
        plan_phase: str | None = "ingestion"
    else:
        factory, identity = _live_seams(cfg)
        plan_phase = None
    root = Path(args.out)
    tag = f"{arm.name}{args.run}"
    pred_path = root / "local-only" / f"{tag}.jsonl"
    if pred_path.exists():
        raise Refused(
            f"{pred_path} exists: a run is never overwritten (nothing is re-run to change a verdict)"
        )
    pred_path.parent.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()

    def on_item(leg: str, item_id: str, row: dict[str, Any]) -> None:
        line = json.dumps(
            {"leg": leg, "item_id": item_id, **row}, ensure_ascii=False, sort_keys=True
        )
        with lock, pred_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    header = {
        "card": "TC-FA-4",
        "adapter": args.adapter,
        "arm": arm.name,
        "run": args.run,
        "prompt": str(arm.prompt),
        "rendered_sha256": arm.rendered_sha256,
        "first_class": list(arm.first_class),
        "toml": str(toml_path),
        "toml_sha256": hashlib.sha256(toml_path.read_bytes()).hexdigest(),
        "go": args.go,
        "rehearse": bool(args.rehearse),
        "git_head": _git_head(),
        "started_utc": _utc(),
        "sources": legs.sources,
        "call_ceiling": ceiling,
    }
    _dump(root / f"{tag}.run.json", {**header, "state": "started"})
    res = run_arm(
        legs,
        arm,
        args.run,
        cfg.toml,
        factory,
        identity,
        spec,
        on_item=on_item,
        plan_phase=plan_phase,
    )
    doc = {
        **header,
        "state": "finished",
        "finished_utc": _utc(),
        "width": res.width,
        "aliases": list(res.aliases),
        "legs": res.legs,
        "voids": res.voids,
        "canary": res.canary,
        "ledger": res.ledger,
    }
    _dump(root / f"{tag}.run.json", doc)
    print(
        f"RUN {tag} adapter={args.adapter} items={items} width={res.width} calls={res.ledger.get('calls')} "
        f"voids={len(res.voids)} leg_voids={sum(len(v['voids']) for v in res.legs.values())}"
    )
    return 0 if not res.voids else 3


def _read_run(
    root: Path, tag: str, legs: legs_mod.LegSet
) -> tuple[dict[str, list[Tally]], dict[str, Any]]:
    from km.evalx.adapters import ExtractionPrediction

    meta = json.loads((root / f"{tag}.run.json").read_text(encoding="utf-8"))
    by_id = {(u.leg, u.item_id): u for u in legs.all_units()}
    out: dict[str, list[Tally]] = {}
    for line in jsonl_lines((root / "local-only" / f"{tag}.jsonl").read_text(encoding="utf-8")):
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("error_class") or row.get("prediction") is None:
            continue
        unit = by_id.get((row["leg"], row["item_id"]))
        if unit is None:
            raise Refused(f"{tag}: an item not in the legs ({row['leg']})")
        pred = ExtractionPrediction.model_validate(row["prediction"])
        out.setdefault(unit.leg, []).append(tally(unit, pred))
        if unit.leg != "fa":
            sr = meta.setdefault("_span_recall", {}).setdefault(unit.leg, [0, 0])
            got, n = span_recall(unit, pred)
            sr[0] += got
            sr[1] += n
        rep = meta.setdefault("_report", {}).setdefault(
            unit.leg, {"units": 0, "claims": 0, "spans": [], "o2o": [0, 0]}
        )
        rep["units"] += 1
        rep["claims"] += len(pred.claims)
        rep["spans"].extend(c.span.char_end - c.span.char_start for c in pred.claims)
        if unit.leg == "fa":
            got, n = one_to_one_cover(unit, pred)
            rep["o2o"][0] += got
            rep["o2o"][1] += n
    return out, meta


#: The four runs of each card, control first. ``a0`` gates A0 -> B (the whole bump, R-142-120's before/after; D-164
#: option 1); ``a0a`` (A0 -> A, the non-Farsi part with D2) is REPORT-ONLY: the H-VERSION D2 kit gates D2 itself.
CARD_RUNS = {
    "ab": (("A", 1), ("A", 2), ("B", 1), ("B", 2)),
    "a0": (("A0", 1), ("A0", 2), ("B", 1), ("B", 2)),
    "a0a": (("A0", 1), ("A0", 2), ("A", 1), ("A", 2)),
}
REPORT_ONLY_CARDS = frozenset({"a0a"})
#: D-200 zero-call fallback (option 1), printed on every a0a reading
A0A_NOTE = (
    "A0 -> A is report-only (D-164): the H-VERSION D2 kit gates the D2 sentence; EXCEPT (D-200 fallback) when the "
    "kit's B phase reads d_BB above 0.04 on a bar leg, this a0a reading gates D2 instead: only one of the two gates "
    "applies; the base differs (A0 -> A is the sentence on the non-Farsi base, not the kit's Farsi candidate)"
)


def build_leg_runs(
    runs: list[tuple[dict[str, list[Tally]], dict[str, Any]]], legs: legs_mod.LegSet
) -> dict[str, verdict_mod.LegRuns]:
    """The four runs of a card as LegRuns. A run that cannot be a reading of a leg VOIDS that leg (NO READING):
    a rehearsal run, a run that did not finish or has no record of the leg, a recorded item count that is not the
    leg's size, or scored items plus errored items short of the leg's size (a partial run is never a verdict)."""
    out: dict[str, verdict_mod.LegRuns] = {}
    for leg, units in legs.units.items():
        if not units:
            continue
        t = [r[0].get(leg, []) for r in runs]
        voids: list[str] = []
        errors: list[int] = []
        for (_tallies, meta), scored in zip(runs, t, strict=True):
            tag = f"{meta.get('arm')}{meta.get('run')}"
            lm = (meta.get("legs") or {}).get(leg)
            if meta.get("rehearse"):
                voids.append(f"run {tag} is a rehearsal (--rehearse): never a reading")
            if meta.get("state") != "finished":
                voids.append(f"run {tag} did not finish")
            if lm is None:
                voids.append(f"run {tag} has no record of leg {leg}")
                errors.append(0)
                continue
            voids.extend(lm.get("voids") or [])
            err = int(lm.get("errors") or 0)
            errors.append(err)
            voids.extend(meta.get("voids") or [])
            if int(lm.get("items") or 0) != len(units):
                voids.append(
                    f"run {tag} recorded {lm.get('items')} items of leg {leg}, the leg has {len(units)}"
                )
            trunc = int(lm.get("truncated") or 0)
            if trunc / len(units) > verdict_mod.STOP_ERROR_SHARE:
                voids.append(
                    f"run {tag}: {trunc} truncated extract answers on leg {leg} (> {verdict_mod.STOP_ERROR_SHARE:.0%})"
                )
            if len(scored) + err < len(units):
                voids.append(
                    f"run {tag}: {len(scored)} scored + {err} errored items of leg {leg} < {len(units)}: a partial run"
                )
        out[leg] = verdict_mod.LegRuns(
            leg=leg,
            control=(t[0], t[1]),
            treatment=(t[2], t[3]),
            items=len(units),
            voids=sorted(set(voids)),
            errors=tuple(errors),
        )
    return out


def reading_problems(
    metas: list[dict[str, Any]], arms: dict[str, arms_mod.Arm] | None = None
) -> list[str]:
    """Card-level reasons the four runs are NOT A READING (each forces the whole verdict to NO READING)."""
    out: list[str] = []
    if {m.get("adapter") for m in metas} != {"live"}:
        out.append("a run was not --adapter live (EVAL.25)")
    shas = {str(((m.get("sources") or {}).get("fa") or {}).get("path_sha256")) for m in metas}
    if shas != {legs_mod.FA_PACK_SHA256}:
        out.append("the fa pack is not the pinned pack")
    if any(m.get("rehearse") for m in metas):
        out.append("a run is a rehearsal")
    for m in metas:
        arm = (arms or {}).get(str(m.get("arm")))
        if arms is not None and arm is None:
            out.append(
                f"run {m.get('arm')}{m.get('run')}: arm {m.get('arm')!r} is not in the arm file"
            )
        elif arm is not None and m.get("toml_sha256") != arm.toml_sha256:
            out.append(
                f"run {m.get('arm')}{m.get('run')} ran a km.toml whose sha256 is not the arm file's"
            )
    return out


def score_runs(
    root: Path, card: str, legs: legs_mod.LegSet, arms: dict[str, arms_mod.Arm]
) -> tuple[dict[str, Any], dict[str, verdict_mod.LegRuns]]:
    """The verdict of one card from its four run files (text-free result, and the LegRuns behind it)."""
    runs = [_read_run(root, f"{a}{r}", legs) for a, r in CARD_RUNS[card]]
    adapters = {m.get("adapter") for _, m in runs}
    leg_runs = build_leg_runs(runs, legs)
    res = verdict_mod.decide(leg_runs, name=f"tcfa4/{card}")
    problems = reading_problems([m for _, m in runs], arms)
    fa_units = legs.units.get("fa") or ()
    if len(fa_units) == legs_mod.FA_PACK_UNITS:
        vp = legs_mod.fa_vector_problem(fa_units)
        if vp:
            problems.append(vp)
    if problems:
        res["verdict_unforced"] = res["verdict"]
        res["verdict"] = "NO READING"
        res["not_a_reading"] = problems
        res["note"] = "NOT A READING: " + "; ".join(problems)
    res["plane_report_only"] = {
        f"{m.get('arm')}{m.get('run')}": {
            "extract_truncated": (m.get("ledger") or {}).get("extract_truncated"),
            "extract_repairs": ((m.get("ledger") or {}).get("by_kind") or {}).get(
                "extract_repair", 0
            ),
            "call_errors": (m.get("ledger") or {}).get("errors"),
        }
        for _, m in runs
    }
    res["card"] = card
    if card in REPORT_ONLY_CARDS:
        res["note_report_only"] = A0A_NOTE
        res["d2_gate_verdict"] = verdict_mod.d2_gate_verdict(res["legs"])
    res["span_recall_report_only"] = {
        f"{m.get('arm')}{m.get('run')}": {
            leg: (v[0] / v[1] if v[1] else None) for leg, v in (m.get("_span_recall") or {}).items()
        }
        for _, m in runs
    }
    res["adapters"] = sorted(str(a) for a in adapters)
    res["shape_report_only"] = {
        f"{m.get('arm')}{m.get('run')}": {
            leg: {
                "claims_per_unit": (r["claims"] / r["units"]) if r["units"] else None,
                "median_claim_span_chars": (
                    sorted(r["spans"])[len(r["spans"]) // 2] if r["spans"] else None
                ),
                "one_to_one_cover_recall": (r["o2o"][0] / r["o2o"][1]) if r["o2o"][1] else None,
            }
            for leg, r in (m.get("_report") or {}).items()
        }
        for _, m in runs
    }
    res["plane_report_only_per_leg"] = {
        f"{m.get('arm')}{m.get('run')}": {
            leg: (lm or {}).get("truncated") for leg, lm in (m.get("legs") or {}).items()
        }
        for _, m in runs
    }
    return res, leg_runs


def cmd_score(args: argparse.Namespace) -> int:
    legs = _legs(args)
    root = Path(args.runs_root)
    arms = arms_mod.load_arms(Path(args.arms))
    res, leg_runs = score_runs(root, args.card, legs, arms)
    _dump(
        root / "local-only" / f"tallies-{args.card}.json",
        {
            leg: [[t.to_json() for t in run] for run in (*lr.control, *(lr.treatment or ()))]
            for leg, lr in leg_runs.items()
        },
    )
    _dump(Path(args.out), res)
    print(
        f"VERDICT card={args.card} {res['verdict']} "
        + " ".join(f"{leg}={v['verdict']}" for leg, v in res["legs"].items())
        + (f" ({res['note']})" if "note" in res else "")
    )
    if "d2_gate_verdict" in res:
        print(
            f"D2-GATE (a0a, used only under the D-200/D-206 fallback; en, ru, zh only): {res['d2_gate_verdict']}"
        )
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tcfa4")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("arms-check")
    a.add_argument("--arms", required=True)
    for name in ("audit", "run", "score"):
        s = sub.add_parser(name)
        s.add_argument("--gold-root", default=legs_mod.SUITE_GOLD_ROOT)
        s.add_argument("--fa-pack", required=True)
        s.add_argument("--slice-root")
        # the zero-cost rehearsal's synthetic stand-in pack; a reading keeps the pinned pack (the header records it)
        s.add_argument("--expect-fa-sha256", default=legs_mod.FA_PACK_SHA256)
        if name == "run":
            s.add_argument("--arms", required=True)
            s.add_argument("--arm", required=True, choices=arms_mod.ARM_NAMES)
            s.add_argument("--run", required=True, type=int, choices=(1, 2))
            s.add_argument("--out", required=True)
            s.add_argument("--go")
            s.add_argument("--expect-root", required=True)
            s.add_argument("--expect-thinking", required=True, choices=("absent", "false", "true"))
            s.add_argument("--adapter", required=True, choices=("live", "stub"))
            s.add_argument("--rehearse", action="store_true")
            s.add_argument("--call-ceiling", type=int, default=0)
            s.add_argument("--width", type=int)
        if name == "score":
            s.add_argument("--runs-root", required=True)
            s.add_argument("--card", required=True, choices=sorted(CARD_RUNS))
            s.add_argument("--out", required=True)
            s.add_argument(
                "--arms",
                required=True,
                help="the arm file: the toml sha256 each run recorded is checked against it",
            )
    c = sub.add_parser("cost")
    c.add_argument("--with-slice", action="store_true")
    c.add_argument("--arms", default="A,B,A0")
    c.add_argument("--rate", action="append")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return {
            "arms-check": cmd_arms_check,
            "audit": cmd_audit,
            "cost": cmd_cost,
            "run": cmd_run,
            "score": cmd_score,
        }[args.cmd](args)
    except (Refused, ValueError, OSError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
