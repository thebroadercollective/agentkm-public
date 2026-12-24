"""L14, the report-only Farsi gold-gate reading (R-142-189; lane s143-fagate; card TEST-CARD-L14-fa-gate.txt).

What it reads: what the Wave 10 km-eval gate-row write WOULD write for each Farsi frame cell,
on the committed Farsi synthetic slice (``eval/gold/extraction/passages-fa.jsonl``, 84 passages, 12 per cell), scored
by the production scorer WITH the Persian fold (``km.evalx.scoring.extraction``) and the production gate rule
(``km.evalx.report.evaluate_gates`` over ``km.toml [gates]``, the report-only declaration honoured). It writes NO
database row of any kind: nothing here imports a gate writer (``tests/unit/eval_tools/test_l14fa.py`` pins that), so
the fa evaluation-write hold (D-456) holds by construction.

``python -m l14fa.cli <command>`` with ``PYTHONPATH=src:eval/tools``:

* ``audit --out FILE``                                    C2: the pack's counts per cell, its pinned hash, the cell set;
* ``run --adapter stub-perfect|synth-drop30|synth-drop50|synth-drop80|synth-swap40|live --run N --out ROOT [--go RULING]``
  one run over the 84 fa passages. ``stub-perfect`` (gold as predictions) and the graded synthesized known-worse
  outputs (``WORSE``: 30, 50 or 80 % of each cell's gold claims dropped, 40 % given a wrong value; R-139-13) are the
  zero-cost C3 legs; ``live`` is the
  deployed extractor through the gateway (``LiveExtractionClaimAdapter``) and needs ``--go`` and a process-env gateway
  URL (OI-959). Predictions go to ``ROOT/local-only/<adapter><N>.jsonl`` (model text); ``ROOT/<adapter><N>.run.json``
  is text-free (identity, counters, plane faults per passage id);
* ``score --runs ROOT/<a>1 ROOT/<a>2 --out FILE``          the verdict: per run and cell the rows a write would write,
  the cell word, its bootstrap repeatability (C4), and the final word under the two-run rule, with the action C0 pins.

The rule (card section C0):
  per run, a cell reads PASS when every row it would write passes, FAIL when any fails, NO READING when it would write
  no f1 row, any of its passages had a plane fault (a truncation, a missing prediction), or the run's extraction
  counters show any fault (``FAULT_COUNTERS``: the whole run is void); a word whose bootstrap
  P(same word) over the cell's passages is below 0.95 becomes NO READING ("not shown repeatable", EVAL.06); the final
  word is the two runs' word when they agree (run 1 and run 2 of one adapter and, live, one extractor version),
  otherwise NO READING. ``paper`` is HELD by R-142-249: its word is reported, its action is NO READING's whatever it
  reads, until the paper gap is measured and fixed. A PASS whose rows include a lit-marginal one (INV.05b, passing by
  < 0.01) is flagged ``lit_marginal`` and takes NO READING's action (the written row would leave the cell advisory).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from km.claims.strata import CLAIM_ELIGIBLE_SOURCE_TYPES
from km.claims.strata_margin import is_marginal
from km.common.jsonl import jsonl_lines
from km.evalx.adapters import ExtractionPrediction
from km.evalx.goldset import ExtractionPassage, GoldClaim, GoldSuite, load_suite
from km.evalx.report import evaluate_gates
from km.evalx.scoring.extraction import score_extraction

PURPOSE = "eval"
LANGUAGE = "fa"
#: The committed extraction suite the reading is pinned to (manifest content_hash, 560 items incl. the 84 fa).
SUITE_HASH = "d1f3297c03244b33b65d243bca96a24573c4123c0bda6d3abaa824dd824a4a76"
FA_ITEMS = 84
PER_CELL = 12
BOOT_N = 2000
BOOT_SEED = 14
C4_MIN = 0.95
PASS, FAIL, NO_READING = "PASS", "FAIL", "NO READING"
#: C0: the three pairwise-different actions (EVAL.02). The owner decides the consequence (EVAL.10); these are what the
#: Farsi gate packet OFFERS him per cell.
ACTIONS: dict[str, str] = {
    PASS: "offered for the Wave 10 gate write: the cell's facts become trusted on a borrowed synthetic check "
    "(trust T1-transferred)",
    FAIL: "the row may be written: the cell stays 'not yet verified' as it is today, and is listed for a measured "
    "Farsi check on the Wave 10 store",
    NO_READING: "no row for this cell at the Wave 10 gate write (the hold stays for it); re-read on the Wave 10 store",
}
#: Extraction counters that mark a PLANE fault (a request that did not return a usable answer). The adapter sums them
#: over the whole run (only truncations are kept per passage), so a non-zero value VOIDS the run: every cell of it
#: reads NO READING. ``grounding_failures`` is not here: an ungrounded claim is the extractor's measured behaviour.
#: EVAL.33, the empty answer: a passage for which the extractor returns no claim and no fault counter moves is scored
#: as found-nothing (a miss), never as a fault.
FAULT_COUNTERS = ("json_failures", "truncation_failures", "budget_overflow")
#: Cells whose action is NO READING's whatever they read, by an owner ruling.
HELD: dict[str, str] = {
    "paper": "R-142-249: Farsi paper facts are not trusted before the paper gap is measured and fixed",
}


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


def load_fa(gold_root: Path) -> tuple[GoldSuite, list[ExtractionPassage]]:
    """The pinned suite and its fa passages; refuses on a hash, count or cell-set mismatch (C2)."""
    suite = load_suite(gold_root, "extraction")
    if suite.manifest.content_hash != SUITE_HASH:
        raise Refused(f"suite content_hash {suite.manifest.content_hash} != pinned {SUITE_HASH}")
    items = [p for p in suite.items if isinstance(p, ExtractionPassage) and p.language == LANGUAGE]
    cells = Counter(p.source_type for p in items)
    if len(items) != FA_ITEMS or set(cells) != set(CLAIM_ELIGIBLE_SOURCE_TYPES):
        raise Refused(
            f"fa items {len(items)} / cells {sorted(cells)} != {FA_ITEMS} over the claim-eligible set"
        )
    if any(n != PER_CELL for n in cells.values()):
        raise Refused(f"cell sizes {dict(cells)} != {PER_CELL} each")
    return suite, items


def audit(gold_root: Path) -> dict[str, Any]:
    _suite, items = load_fa(gold_root)
    per: dict[str, dict[str, int]] = {}
    for p in items:
        c = per.setdefault(p.source_type, Counter())
        c["passages"] += 1
        c["claims"] += len(p.claims)
        c["entities"] += len(p.entities)
        c["relations"] += len(p.relations)
        c["passages_without_claims"] += int(not p.claims)
        for cl in p.claims:
            c[f"modality:{cl.modality}"] += 1
    return {
        "suite_hash": SUITE_HASH,
        "cell_set": sorted(f"{st}/{LANGUAGE}" for st in CLAIM_ELIGIBLE_SOURCE_TYPES),
        "held": {f"{k}/{LANGUAGE}": v for k, v in HELD.items()},
        "per_cell": {f"{k}/{LANGUAGE}": dict(sorted(v.items())) for k, v in sorted(per.items())},
        "totals": {
            "passages": len(items),
            "claims": sum(len(p.claims) for p in items),
            "relations": sum(len(p.relations) for p in items),
        },
    }


# ------------------------------------------------------------------------------------------------ predictions


def _perfect(p: ExtractionPassage) -> ExtractionPrediction:
    return ExtractionPrediction(entities=p.entities, relations=p.relations, claims=p.claims)


#: The graded synthesized known-worse outputs (R-139-13): (fraction of a cell's gold claims affected, how).
WORSE: dict[str, tuple[float, str]] = {
    "synth-drop30": (0.3, "drop"),
    "synth-drop50": (0.5, "drop"),
    "synth-swap40": (0.4, "swap"),
    "synth-drop80": (0.8, "drop"),
}
ADAPTERS = ("stub-perfect", *WORSE, "live")


def _worse(
    items: list[ExtractionPassage], frac: float, how: str
) -> dict[str, ExtractionPrediction]:
    """Per cell, the first round(frac * n) gold claims (passages in id order; claims in span order) are dropped
    ("drop") or given a wrong value ("swap": the value gains a trailing "9", so the claim no longer matches and
    counts as one wrong prediction). Every other claim, entity and relation is the gold's."""
    by_cell: dict[str, list[tuple[str, int]]] = {}
    for p in sorted(items, key=lambda p: p.id):
        for i, _c in enumerate(
            sorted(p.claims, key=lambda c: (c.span.char_start, c.span.char_end))
        ):
            by_cell.setdefault(p.source_type, []).append((p.id, i))
    hit = {k for refs in by_cell.values() for k in refs[: round(frac * len(refs))]}
    out: dict[str, ExtractionPrediction] = {}
    for p in items:
        claims: list[GoldClaim] = []
        for i, c in enumerate(sorted(p.claims, key=lambda c: (c.span.char_start, c.span.char_end))):
            if (p.id, i) not in hit:
                claims.append(c)
            elif how == "swap":
                claims.append(c.model_copy(update={"value_raw": c.value_raw + "9"}))
        out[p.id] = ExtractionPrediction(entities=p.entities, relations=p.relations, claims=claims)
    return out


@dataclass
class RunResult:
    preds: dict[str, ExtractionPrediction]
    record: dict[str, Any]


def predict(adapter_name: str, suite: GoldSuite, items: list[ExtractionPassage], *, go: str | None,
            width: int | None, phase: str | None = None) -> RunResult:  # fmt: skip
    record: dict[str, Any] = {"adapter": adapter_name, "items": len(items), "faults_by_item": {}}
    if adapter_name == "stub-perfect":
        record["adapter_kind"] = "stub"
        return RunResult({p.id: _perfect(p) for p in items}, record)
    if adapter_name in WORSE:
        record["adapter_kind"] = "stub"
        return RunResult(_worse(items, *WORSE[adapter_name]), record)
    if adapter_name != "live":
        raise Refused(f"unknown adapter {adapter_name!r}")
    if not go:
        raise Refused(
            "--adapter live needs --go <ruling or D-row that approved this run> (card section RUN)"
        )
    from passrecall.drive import resolve_extract_width

    from km.claims.prompt import live_extractor_version
    from km.common.config import driver_plane_urls, load_config
    from km.evalx.adapters import get_adapter
    from km.evalx.runner import _predictions

    driver_plane_urls(
        gateway=True, dispatcher=True
    )  # OI-959: the plane comes from the process env, or refuse
    config = load_config()
    try:
        # ``phase`` None = the phase km.toml states; "ingestion" sizes the width from the ingestion caps while the
        # configuration still states retrieval (the owner's serve and [system].phase can disagree, PLANE.03).
        plan = resolve_extract_width(dict(config.toml), width, phase=phase)
    except ValueError as exc:
        raise Refused(f"extract width: {exc}") from exc
    adapter = get_adapter("extraction", "live", gold=suite)
    adapter.warm_up()  # type: ignore[attr-defined]
    sub = suite.model_copy(update={"items": list(items)})
    fanout: dict[str, object] = {}
    preds = _predictions(
        "extraction", adapter, sub, suite_dir=Path("eval/gold/extraction"), k=10, fanout_k=plan.k,
        fanout_out=fanout,
    )  # fmt: skip
    counters = dict(getattr(adapter, "extract_counters", {}))
    record.update(
        adapter_kind=adapter.info.kind,  # type: ignore[attr-defined]
        go=go,
        extractor_version=live_extractor_version(),
        width=plan.k,
        engine_caps=plan.caps,
        fanout=fanout,
        extract_counters=counters,
        faults_by_item=dict(getattr(adapter, "truncations_by_item", {})),
    )
    if record["adapter_kind"] != "live":  # EVAL.25
        raise Refused(f"the live leg ran on a {record['adapter_kind']!r} adapter")
    return RunResult(
        {k: v for k, v in preds.items() if isinstance(v, ExtractionPrediction)}, record
    )


def write_run(root: Path, adapter_name: str, run: int, res: RunResult) -> Path:
    stem = f"{adapter_name}{run}"
    (root / "local-only").mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"id": k, "pred": v.model_dump(mode="json")}, ensure_ascii=False) for k, v in
             sorted(res.preds.items())]  # fmt: skip
    body = "\n".join(lines) + "\n"
    (root / "local-only" / f"{stem}.jsonl").write_text(body, encoding="utf-8")
    rec = dict(res.record, run=run, utc=_utc(), git_head=_git_head(),
               preds_sha256=hashlib.sha256(body.encode("utf-8")).hexdigest())  # fmt: skip
    out = root / f"{stem}.run.json"
    out.write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return out


def read_run(stem: Path) -> tuple[dict[str, ExtractionPrediction], dict[str, Any]]:
    rec = json.loads(stem.with_name(stem.name + ".run.json").read_text(encoding="utf-8"))
    body = (stem.parent / "local-only" / f"{stem.name}.jsonl").read_text(encoding="utf-8")
    if hashlib.sha256(body.encode("utf-8")).hexdigest() != rec["preds_sha256"]:
        raise Refused(f"{stem}: predictions file does not match its run record")
    preds = {}
    for line in jsonl_lines(body):
        row = json.loads(line)
        preds[row["id"]] = ExtractionPrediction.model_validate(row["pred"])
    return preds, rec


# ------------------------------------------------------------------------------------------------ the rule


def cell_rows(items: list[ExtractionPassage], preds: dict[str, ExtractionPrediction], gates_cfg: dict,
              report_only: frozenset[str]) -> dict[str, list[dict[str, Any]]]:  # fmt: skip
    """Per fa cell, the rows a km-eval gate-row write would write: the production per-stratum gates, report-only ones out."""
    scores = score_extraction(items, preds)
    out: dict[str, list[dict[str, Any]]] = {}
    for g in evaluate_gates(scores, gates_cfg, report_only=report_only):
        if g.stratum is None or g.report_only or g.stratum.get("language") != LANGUAGE:
            continue
        out.setdefault(g.stratum["source_type"], []).append(
            {
                "metric": g.metric,
                "measured": round(g.measured, 6),
                "threshold": g.threshold,
                "passing": g.passing,
                # INV.05b: a row that passes by < MARGIN leaves the cell advisory in production (km.strata_gates
                # .marginal; the Python twin is strata_margin.is_marginal).
                "marginal": is_marginal(
                    stage="extraction",
                    metric=g.metric,
                    measured=g.measured,
                    threshold=g.threshold,
                    passing=g.passing,
                ),
            }
        )
    return out


def word(rows: list[dict[str, Any]] | None, faulted: bool) -> str:
    if faulted or not rows or not any(r["metric"] == "f1" for r in rows):
        return NO_READING
    return PASS if all(r["passing"] for r in rows) else FAIL


def bootstrap_same(cell_items: list[ExtractionPassage], preds: dict[str, ExtractionPrediction], observed: str,
                   gates_cfg: dict, report_only: frozenset[str], *, n: int = BOOT_N, seed: int = BOOT_SEED) -> float:  # fmt: skip
    """P(same word) when the cell's passages are re-drawn with replacement (EVAL.06; byte-deterministic by seed)."""
    rng = random.Random(seed)
    st = cell_items[0].source_type
    same = 0
    for _ in range(n):
        draw = [cell_items[rng.randrange(len(cell_items))] for _ in cell_items]
        rows = cell_rows(draw, preds, gates_cfg, report_only).get(st)
        same += int(word(rows, False) == observed)
    return same / n


def score_runs(items: list[ExtractionPassage], runs: list[tuple[dict[str, ExtractionPrediction], dict[str, Any]]],
               gates_cfg: dict, report_only: frozenset[str], *, boot_n: int = BOOT_N) -> dict[str, Any]:  # fmt: skip
    if len(runs) != 2:
        raise Refused("the rule reads exactly two runs")
    kinds = {r[1].get("adapter_kind") for r in runs}
    if len(kinds) != 1:
        raise Refused(f"the two runs are of different adapter kinds {sorted(map(str, kinds))}")
    # Two DIFFERENT runs of the SAME arm (code review finding 2): run numbers {1, 2}, one adapter, and for a live leg
    # one extractor version; the same run file twice would make "the two runs agree" vacuous.
    if sorted(r[1].get("run") for r in runs) != [1, 2]:  # type: ignore[type-var]
        raise Refused(f"the rule reads run 1 and run 2, got {[r[1].get('run') for r in runs]}")
    if len({r[1].get("adapter") for r in runs}) != 1:
        raise Refused(
            f"the two runs are of different adapters {[r[1].get('adapter') for r in runs]}"
        )
    if kinds == {"live"} and (
        len({r[1].get("extractor_version") for r in runs}) != 1
        or not runs[0][1].get("extractor_version")
    ):
        raise Refused(
            f"the two live runs differ in extractor_version {[r[1].get('extractor_version') for r in runs]}"
        )
    by_cell: dict[str, list[ExtractionPassage]] = {}
    for p in items:
        by_cell.setdefault(p.source_type, []).append(p)
    cells: dict[str, Any] = {}
    for st in sorted(by_cell):
        per_run = []
        for preds, rec in runs:
            faults = rec.get("faults_by_item") or {}
            counters = rec.get("extract_counters") or {}
            run_void = any(int(counters.get(k, 0) or 0) > 0 for k in FAULT_COUNTERS)
            faulted = (
                run_void
                or any(p.id in faults for p in by_cell[st])
                or any(p.id not in preds for p in by_cell[st])
            )
            rows = cell_rows(by_cell[st], preds, gates_cfg, report_only).get(st)
            w = word(rows, faulted)
            p_same = (
                None
                if w == NO_READING
                else bootstrap_same(by_cell[st], preds, w, gates_cfg, report_only, n=boot_n)
            )
            final_run = w if p_same is None or p_same >= C4_MIN else NO_READING
            per_run.append({"rows": rows, "word": w, "p_same_word": p_same, "word_after_c4": final_run,
                            "faulted": faulted})  # fmt: skip
        words = {r["word_after_c4"] for r in per_run}
        final = words.pop() if len(words) == 1 else NO_READING
        # INV.05b: a PASS resting on a lit-marginal row would leave the cell advisory if written: NO READING's action.
        lit_marginal = final == PASS and any(
            row.get("marginal") for r in per_run for row in (r["rows"] or [])
        )
        action_word = NO_READING if st in HELD or lit_marginal else final
        cells[f"{st}/{LANGUAGE}"] = {
            "runs": per_run,
            "word": final,
            "held": HELD.get(st),
            "lit_marginal": lit_marginal,
            "action": ACTIONS[action_word],
        }
    tally = Counter(c["word"] for c in cells.values())
    return {
        "rule": {"c4_min": C4_MIN, "boot_n": boot_n, "boot_seed": BOOT_SEED, "two_run": True},
        "adapter_kind": kinds.pop(),
        "runs": [r[1] for r in runs],
        "cells": cells,
        "tally": dict(sorted(tally.items())),
        "writes_rows": False,
    }


# ------------------------------------------------------------------------------------------------ cli


def _gates_and_report_only() -> tuple[dict, frozenset[str]]:
    from km.common.config import load_config
    from km.evalx.runner import report_only_gates

    config = load_config()
    return dict(config.toml.get("gates", {})), report_only_gates(config)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="l14fa.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("audit")
    a.add_argument("--gold-root", type=Path, default=Path("eval/gold"))
    a.add_argument("--out", type=Path, required=True)
    r = sub.add_parser("run")
    r.add_argument("--gold-root", type=Path, default=Path("eval/gold"))
    r.add_argument("--adapter", choices=ADAPTERS, required=True)
    r.add_argument("--run", type=int, choices=(1, 2), required=True)
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--go", default=None)
    r.add_argument("--width", type=int, default=None)
    r.add_argument("--phase", choices=("ingestion",), default=None)
    s = sub.add_parser("score")
    s.add_argument("--gold-root", type=Path, default=Path("eval/gold"))
    s.add_argument("--runs", type=Path, nargs=2, required=True)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--boot-n", type=int, default=BOOT_N)
    ns = ap.parse_args(argv)
    try:
        if ns.cmd == "audit":
            ns.out.write_text(
                json.dumps(audit(ns.gold_root), indent=1, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            print(f"AUDIT-DONE {ns.out}")
            return 0
        if ns.cmd == "run":
            suite, items = load_fa(ns.gold_root)
            res = predict(ns.adapter, suite, items, go=ns.go, width=ns.width, phase=ns.phase)
            print(f"RUN-DONE {write_run(ns.out.resolve(), ns.adapter, ns.run, res)}")
            return 0
        _suite, items = load_fa(ns.gold_root)
        gates_cfg, report_only = _gates_and_report_only()
        verdict = score_runs(items, [read_run(p.resolve()) for p in ns.runs], gates_cfg, report_only,
                             boot_n=ns.boot_n)  # fmt: skip
        ns.out.write_text(json.dumps(verdict, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"SCORE-DONE {ns.out} tally={verdict['tally']}")
        return 0
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
