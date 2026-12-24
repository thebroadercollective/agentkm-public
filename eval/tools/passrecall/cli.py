"""The OI-793 runline: ``python -m passrecall.cli <subcommand>`` (from ``eval/tools``), or ``passrecall.cli.main``.

Zero-cost subcommands (no model call, no database, no network):

* ``audit``       the pack item audit and counts (card field C2);
* ``plan``        the computed cost of the reading (units, width, calls, tokens, wall time);
* ``calibrate``   the bars and the card's evidence lines from STORED real outputs, with their identity;
* ``score``       a capture re-scored into its reading (byte-deterministic);
* ``known-worse`` a class of fact dropped from a capture, re-scored (the planted known-worse on real outputs).

The one subcommand that reaches the model plane:

* ``run``         the reading. It needs ``--go <ruling id>`` and a usable ``--calibration``; with ``--rehearse`` it
                  runs the identity read and the canary unit only, on a throwaway root, and writes no reading. Its
                  live branch builds ONE gateway client per unit (``km.common.llm.LLMClient``, so every request
                  self-admits at the dispatcher) and hands all plane work to ``drive.run_reading``, which fans out
                  at the extract engines' own caps. This module makes no generation call of its own.

Text: the pack, stored reference outputs and the run's prepare outputs carry corpus text. They are read from, and
written to, a ``local-only/`` directory only; every other file this runline writes is text-free.

Exit codes: 0 done (for ``run``: a PASS or FAIL reading was taken; for ``--rehearse``: the canary gate passed);
2 refused before any work (a missing GO, an existing run root, text outside ``local-only/``, a phase in which the
extract engines are not served, a width above their caps, a live run without the dispatcher's address); 3 the work
ran and its result is unusable (NO READING, a calibration that is not usable, a failed audit).

A run root is written AS THE RUN GOES: ``run.json`` says ``"state": "started"`` from the first moment and the
text-free capture gains one line per finished unit, so a process that dies leaves a root that says so and that
re-scores to NO READING. ``calls.jsonl``, the final ``run.json`` and the reading are written when the run returns.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from km.common.jsonl import read_jsonl
from passrecall import arms, calibrate, capture, cost, drive, reading, verdict
from passrecall.pack import Pack, audit_pack, load_pack

if TYPE_CHECKING:
    from km.common.config import Config

REPO = Path(__file__).resolve().parents[3]
PURPOSE = "oi793-passrecall"


class Refused(Exception):
    """The runline refuses before doing any work (exit 2)."""


def _local_only(path: str | Path, what: str) -> Path:
    p = Path(path)
    if "local-only" not in p.resolve().parts:
        raise Refused(
            f"{what} carries corpus text and must live under a local-only/ directory: {p}"
        )
    return p


def _write_json(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def _write_jsonl(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in rows),
        encoding="utf-8",
    )


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _pack(args: argparse.Namespace) -> Pack:
    return load_pack(_local_only(args.pack, "the pack"))


def _bars(path: str | Path) -> verdict.Bars:
    p = Path(path)
    return verdict.Bars.from_calibration(
        json.loads(p.read_text(encoding="utf-8")), sha256=_sha256_file(p)
    )


def _new_root(path: str | Path) -> Path:
    root = Path(path)
    if root.exists() and any(root.iterdir()):
        raise Refused(
            f"the output root exists and is not empty (a run root is never overwritten): {root}"
        )
    root.mkdir(parents=True, exist_ok=True)
    return root


def _utc() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _git_head() -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, check=False
    )
    return proc.stdout.strip() or "unknown"


# ---------------------------------------------------------------------------------------------- zero-cost


def cmd_audit(args: argparse.Namespace) -> int:
    pack = _pack(args)
    audit = audit_pack(pack)
    out = Path(args.out)
    _write_json(out / "pack-audit.json", audit)
    by_class = " ".join(
        f"{k} {audit['chunks_by_class'][k]}/{audit['facts_by_class'][k]}"
        for k in audit["chunks_by_class"]
    )
    lang = " ".join(
        f"{k} {audit['scored_chunks_by_language'][k]}/{audit['facts_by_language'].get(k, 0)}"
        for k in audit["scored_chunks_by_language"]
    )
    state = "PASS" if audit["audit_pass"] else "FAIL"
    lines = [
        f"passrecall C2 pack: {audit['pack_sha256']}",
        f"passrecall C2 item audit: {state} ({len(audit['problems'])} problem(s) over {audit['facts']} facts: every "
        "anchor inside its chunk, equal to the chunk text at its offsets, occurring once; every chunk the canonical "
        "slice at its span; no fact on an unscored or empty-expected chunk; no duplicate id)",
        f"passrecall C2 counts: items {audit['items']} scored chunks {audit['scored_chunks']} facts {audit['facts']}",
        f"passrecall C2 chunks/facts by class: {by_class}",
        f"passrecall C2 scored chunks/facts by language: {lang}",
        f"passrecall C2 anchor length in characters: min {audit['anchor_chars']['min']} median "
        f"{audit['anchor_chars']['median']} p90 {audit['anchor_chars']['p90']} max {audit['anchor_chars']['max']}",
    ]
    lines += [f"passrecall C2 problem {i}: {p}" for i, p in enumerate(audit["problems"], 1)]
    (out / "pack-audit.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if audit["audit_pass"] else 3


def cmd_plan(args: argparse.Namespace, cfg: Config | None) -> int:
    from km.common.config import load_config

    pack = _pack(args)
    toml = (cfg or load_config()).toml
    plan = cost.plan_cost(
        audit_pack(pack),
        toml,
        replicates=args.replicates,
        tokens_per_extract_call=args.tokens_per_extract_call,
        judge_calls_per_extract_call=args.judge_calls_per_extract_call,
        tps=args.tps,
        n_items=args.items,
    )
    plan["phase_now"] = str((toml.get("system") or {}).get("phase"))
    out = Path(args.out)
    _write_json(out / "plan.json", plan)
    text = cost.render(plan)
    (out / "plan.txt").write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


def _refs_from_file(
    pack: Pack, path: Path
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, str]]]:
    """The text-free captures by label, and each label's stored-run identity (the ``scoring_id`` and ``run_id`` the
    export wrote on every row). A label whose rows carry more than one of either is refused: it is not one run."""
    refs: dict[str, list[dict[str, Any]]] = {}
    ids: dict[str, dict[str, set[str]]] = {}
    for row in read_jsonl(path):
        label, item_id = str(row["label"]), str(row["item_id"])
        refs.setdefault(label, []).append(
            capture.capture_from_output(pack.item(item_id), row["output"], replicate=1, label=label)
        )
        seen = ids.setdefault(label, {"scoring_id": set(), "run_id": set()})
        for key in ("scoring_id", "run_id"):
            if row.get(key):
                seen[key].add(str(row[key]))
    meta: dict[str, dict[str, str]] = {}
    for label, seen in ids.items():
        for key, values in seen.items():
            if len(values) > 1:
                raise Refused(
                    f"the rows of label {label!r} carry {len(values)} different {key}s "
                    f"({', '.join(sorted(values))}): a label is ONE stored run"
                )
        if seen["scoring_id"] and seen["run_id"]:
            meta[label] = {key: next(iter(values)) for key, values in seen.items()}
    return refs, meta


def cmd_calibrate(args: argparse.Namespace) -> int:
    pack = _pack(args)
    refs_path = _local_only(args.refs, "the stored reference outputs")
    refs, meta = _refs_from_file(pack, refs_path)
    inputs: dict[str, Any] = {"refs_sha256": _sha256_file(refs_path)}
    judge_rows = None
    if args.judge_rows:
        judge_path = _local_only(args.judge_rows, "the stored judge rows")
        judge_rows = read_jsonl(judge_path)
        inputs["judge_rows_sha256"] = _sha256_file(judge_path)
    # the export's text-free summary sits beside the local-only directory it wrote (ids, counts, the stored runs'
    # model and code identity); it is read when it is there, and required when it is named
    summary_path = (
        Path(args.export_summary)
        if args.export_summary
        else refs_path.resolve().parent.parent / "export-summary.json"
    )
    stored_runs = None
    if summary_path.exists():
        stored_runs = json.loads(summary_path.read_text(encoding="utf-8")).get("labels") or {}
        inputs["export_summary_sha256"] = _sha256_file(summary_path)
    elif args.export_summary:
        raise Refused(f"no export summary at {summary_path}")
    kw: dict[str, Any] = {
        "n_boot": args.n_boot,
        "seed": args.seed,
        "judge_rows": judge_rows,
        "ref_meta": meta,
        "inputs": inputs,
        "stored_runs": stored_runs,
    }
    doc = calibrate.calibrate(pack, refs, **kw)
    again = calibrate.calibrate(pack, refs, **kw)
    out = Path(args.out)
    _write_json(out / "calibration.json", doc)
    text = calibrate.render(doc) + calibrate.determinism_line(doc, again) + "\n"
    (out / "calibration.txt").write_text(text, encoding="utf-8")
    print(text, end="")
    return 0 if doc["bars_usable"] else 3


def _load_capture(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    units = [dict(u) for u in read_jsonl(path)]
    meta_path = path.parent / "run.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    return units, meta


def _emit_reading(out: Path, doc: Mapping[str, Any]) -> int:
    _write_json(out / "reading.json", doc)
    text = reading.render(doc)
    (out / "reading.txt").write_text(text, encoding="utf-8")
    print(text, end="")
    return 3 if doc["verdict"] == "NO READING" else 0


def cmd_score(args: argparse.Namespace) -> int:
    pack = _pack(args)
    units, meta = _load_capture(Path(args.capture))
    replicates = int(meta.get("replicates") or max((int(u["replicate"]) for u in units), default=1))
    doc = reading.build_reading(
        pack,
        units,
        _bars(args.calibration),
        voids=list(meta.get("voids") or []),
        replicates=replicates,
        item_ids=meta.get("item_ids"),
        run=meta.get("run"),  # outside the digest: the same capture re-scores to the same digest
    )
    return _emit_reading(Path(args.out), doc)


def cmd_known_worse(args: argparse.Namespace) -> int:
    pack = _pack(args)
    units, meta = _load_capture(Path(args.capture))
    planted = [
        arms.drop_class(u, pack.item(str(u["item_id"])), args.drop_class)
        if not u.get("error_class")
        else u
        for u in units
    ]
    replicates = int(meta.get("replicates") or max((int(u["replicate"]) for u in units), default=1))
    doc = reading.build_reading(
        pack,
        planted,
        _bars(args.calibration),
        voids=list(meta.get("voids") or []),
        replicates=replicates,
        item_ids=meta.get("item_ids"),
    )
    doc["arm"] = f"drop-class:{args.drop_class}"
    out = Path(args.out)
    _write_jsonl(out / "capture.jsonl", planted)
    return _emit_reading(out, doc)


# ------------------------------------------------------------------------------------------------- the run


def _live_seams(cfg: Config) -> tuple[Callable[[], Any], Callable[[str], list[str]]]:
    """The gateway client factory and the engine-identity reader of a LIVE run."""
    from km.common.llm import LLMClient
    from km.common.serving import served_model_roots

    def factory() -> Any:
        return LLMClient(cfg, purpose=PURPOSE)

    def identity(alias: str) -> list[str]:
        return served_model_roots(alias, base_url=cfg.llm_base_url, api_key=cfg.llm_api_key)

    return factory, identity


def _run_meta(
    cfg: Config, args: argparse.Namespace, result: drive.RunResult, started: str
) -> dict[str, Any]:
    from km.claims.extract import (
        _ext_cfg,  # the stage's own view of its settings (defaults + km.toml)
    )
    from km.claims.prompt import rendered_prompt_sha256

    ext = _ext_cfg(cfg)
    keys = (
        "extractor_version",
        "endpoint",
        "endpoints",
        "passes_min",
        "passes_max",
        "saturation_epsilon",
        "saturation_stop_signal",
        "invalid_pass_retry_max",
        "batch_chunks_max",
        "context_window_tokens",
        "context_margin_tokens",
        "temperature",
        "guided_json_enabled",
        "attribute_hint_enum",
        "support_validator",
        "support_judge",
        "dense_batch_shrink",
    )
    return {
        "go": args.go,
        "rehearsal": bool(args.rehearse),
        "started_utc": started,
        "finished_utc": _utc(),
        "git_head": _git_head(),
        "extractor_prompt_sha256": rendered_prompt_sha256(cfg.toml),
        "extraction_settings": {k: ext.get(k) for k in keys},
        "extraction_settings_sha256": hashlib.sha256(
            json.dumps(ext, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest(),
        "overrides": {"extraction.claim_capture": False},
        "width": result.width,
        "caps": result.caps,
        "dispatch_mode": result.mode,
        "aliases": list(result.aliases),
        "expect_root": args.expect_root,
        "identity_start": result.identity_start,
        "identity_end": result.identity_end,
        "thinking": {
            "declared_extract": args.expect_thinking_extract,
            "declared_support_judge": "false",
            "observed": result.ledger.get("thinking", {}),
        },
        "canary": result.canary,
        "ledger": result.ledger,
    }


def cmd_run(
    args: argparse.Namespace,
    cfg: Config | None,
    llm_factory: Callable[[], Any] | None,
    identity_reader: Callable[[str], list[str]] | None,
) -> int:
    from km.common.config import PlaneUrlsRefused, driver_plane_urls, load_config

    if not args.rehearse and not args.go:
        raise Refused(
            "a reading needs --go <the owner ruling that approved it>; --rehearse runs the canary only"
        )
    if not args.rehearse and not args.calibration:
        raise Refused(
            "a reading needs --calibration <calibration.json>: there is no bar to read against"
        )
    pack = _pack(args)
    bars = _bars(args.calibration) if args.calibration else None
    config = cfg or load_config()
    if llm_factory is None and cfg is None:
        # OI-959: a live run binds to the plane EXPORTED in this process, never the /etc/km/env fallback (where the
        # guard below could never fire). An injected ``cfg`` (the test seam) is taken as given.
        try:
            config = driver_plane_urls().apply(config)
        except PlaneUrlsRefused as exc:
            raise Refused(f"a live run needs the plane exported in this shell: {exc}") from exc
    if llm_factory is None and not config.dispatch_url:
        raise Refused(
            "a live run needs the dispatcher's address (KM_DISPATCH_URL, from /etc/km/env): without it the client "
            "is not admitted by the dispatcher and every call goes to the one alias [extraction].endpoint names"
        )
    try:  # before the root exists: a refusal leaves nothing behind
        drive.resolve_extract_width(config.toml, args.width)
    except ValueError as exc:
        raise Refused(f"the fan-out width cannot be resolved: {exc}") from exc
    root = _new_root(args.out)
    if llm_factory is None or identity_reader is None:
        live_factory, live_identity = _live_seams(config)
        llm_factory = llm_factory or live_factory
        identity_reader = identity_reader or live_identity
    item_ids: list[str] | None = None
    if args.rehearse:
        item_ids = [drive.canary_item(pack).item_id]
    spec = drive.RunSpec(
        expect_root=args.expect_root,
        expect_thinking_extract=args.expect_thinking_extract,
        replicates=1 if args.rehearse else args.replicates,
        max_calls=args.call_ceiling,
        max_completion_tokens=args.token_ceiling,
        requested_width=args.width,
    )
    raw_path = root / "local-only" / "outputs.jsonl"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_lock = threading.Lock()

    def raw_sink(item_id: str, replicate: int, output: dict[str, Any]) -> None:
        line = json.dumps(
            {"item_id": item_id, "replicate": replicate, "output": output}, ensure_ascii=False
        )
        with raw_lock, raw_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    cap_path = root / "capture.jsonl"

    def on_unit(unit: dict[str, Any]) -> None:
        line = json.dumps(unit, sort_keys=True, ensure_ascii=False)
        with raw_lock, cap_path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    started = _utc()
    declared = item_ids if item_ids is not None else sorted(it.item_id for it in pack.items)
    record: dict[str, Any] = {"replicates": spec.replicates, "item_ids": declared}
    _write_json(
        root / "run.json",
        {
            **record,
            "state": "started",
            "voids": [
                "the run did not finish: no identity read at its end and no call ledger (run.json state: started)"
            ],
            "run": {
                "go": args.go,
                "rehearsal": bool(args.rehearse),
                "started_utc": started,
                "git_head": _git_head(),
            },
        },
    )
    result = drive.run_reading(
        pack,
        config,
        llm_factory,
        identity_reader,
        spec,
        item_ids=item_ids,
        raw_sink=raw_sink,
        on_unit=on_unit,
    )
    meta = _run_meta(config, args, result, started)
    _write_jsonl(cap_path, result.units)  # the same units, now in item and replicate order
    _write_jsonl(root / "calls.jsonl", result.calls)
    _write_json(
        root / "run.json", {**record, "state": "finished", "voids": result.voids, "run": meta}
    )
    if args.rehearse:
        lines = [
            "passrecall REHEARSAL — not a reading: the identity read and the canary unit only",
            f"passrecall rehearsal canary gate: {'passed' if result.canary.get('passed') else 'FAILED'} "
            f"(item {result.canary.get('item_id')}, {result.canary.get('calls')} calls)",
            f"passrecall rehearsal width resolved: {result.width} ({json.dumps(result.caps)})",
            f"passrecall rehearsal thinking observed: {json.dumps(result.ledger.get('thinking', {}))}",
            f"passrecall rehearsal identity at start: {json.dumps(result.identity_start)}",
            f"passrecall rehearsal identity at end: {json.dumps(result.identity_end)}",
            f"passrecall rehearsal calls: {json.dumps(result.ledger.get('by_kind', {}))}",
            f"passrecall rehearsal calls per engine: {json.dumps(result.ledger.get('by_endpoint', {}))}",
        ]
        lines += [f"passrecall rehearsal void {i}: {v}" for i, v in enumerate(result.voids, 1)]
        (root / "rehearsal.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("\n".join(lines))
        return 3 if result.voids else 0
    assert bars is not None
    doc = reading.build_reading(
        pack,
        result.units,
        bars,
        voids=result.voids,
        replicates=spec.replicates,
        item_ids=item_ids,
        run=meta,
    )
    return _emit_reading(root, doc)


# ------------------------------------------------------------------------------------------------ parser


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="passrecall", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--pack", required=True, help="the pack's items.jsonl (under a local-only/ directory)"
        )
        p.add_argument("--out", required=True, help="output directory")

    common(sub.add_parser("audit", help="the pack item audit and counts (zero cost)"))

    p = sub.add_parser("plan", help="the computed cost of the reading (zero cost)")
    common(p)
    p.add_argument("--replicates", type=int, default=2)
    p.add_argument(
        "--items", type=int, default=None, help="items run (default: every item of the pack)"
    )
    p.add_argument(
        "--tokens-per-extract-call",
        type=float,
        required=True,
        help="output tokens, with its source",
    )
    p.add_argument(
        "--judge-calls-per-extract-call", type=float, required=True, help="with its source"
    )
    p.add_argument(
        "--tps",
        type=float,
        default=None,
        help="per-stream decode rate (default: km.toml min_decode_tps)",
    )

    p = sub.add_parser(
        "calibrate", help="the bar and the card evidence from stored real outputs (zero cost)"
    )
    common(p)
    p.add_argument(
        "--refs", required=True, help="JSONL rows {label, item_id, output}; under local-only/"
    )
    p.add_argument(
        "--judge-rows", default=None, help="JSONL rows {label, unit_id, judge}; under local-only/"
    )
    p.add_argument(
        "--export-summary",
        default=None,
        help="the export's text-free summary (default: export-summary.json beside the refs' local-only/ directory)",
    )
    p.add_argument("--n-boot", type=int, default=2000)
    p.add_argument("--seed", type=int, default=793)

    for name, text in (
        ("score", "re-score a capture"),
        ("known-worse", "drop a class of fact, re-score"),
    ):
        p = sub.add_parser(name, help=f"{text} (zero cost)")
        common(p)
        p.add_argument("--capture", required=True, help="a run root's capture.jsonl")
        p.add_argument("--calibration", required=True)
        if name == "known-worse":
            p.add_argument("--drop-class", required=True, choices=("line-list", "table", "prose"))

    p = sub.add_parser("run", help="the reading (MODEL PLANE; needs --go) or its --rehearse canary")
    common(p)
    p.add_argument("--calibration", default=None)
    p.add_argument("--go", default=None, help="the owner ruling that approved this reading")
    p.add_argument(
        "--rehearse", action="store_true", help="identity read + canary unit only; never a reading"
    )
    p.add_argument(
        "--expect-root", required=True, help="the weights root every extract alias must report"
    )
    p.add_argument(
        "--expect-thinking-extract",
        required=True,
        choices=capture.THINKING_STATES,
        help="the thinking setting production's extract call states (absent = no chat-template switch)",
    )
    p.add_argument("--replicates", type=int, default=2)
    p.add_argument(
        "--call-ceiling",
        type=int,
        required=True,
        help="from the plan (passrecall plan call ceiling)",
    )
    p.add_argument(
        "--token-ceiling", type=int, default=0, help="output tokens; from the plan; 0 = none"
    )
    p.add_argument(
        "--width", type=int, default=None, help="may LOWER the fan-out; refused above the caps"
    )
    return ap


def main(
    argv: Sequence[str] | None = None,
    *,
    cfg: Config | None = None,
    llm_factory: Callable[[], Any] | None = None,
    identity_reader: Callable[[str], list[str]] | None = None,
) -> int:
    """Run one subcommand. ``cfg`` / ``llm_factory`` / ``identity_reader`` are the test seams of ``run`` and
    ``plan``; a live run leaves them unset and builds them from the deployed configuration."""
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "audit":
            return cmd_audit(args)
        if args.cmd == "plan":
            return cmd_plan(args, cfg)
        if args.cmd == "calibrate":
            return cmd_calibrate(args)
        if args.cmd == "score":
            return cmd_score(args)
        if args.cmd == "known-worse":
            return cmd_known_worse(args)
        return cmd_run(args, cfg, llm_factory, identity_reader)
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
