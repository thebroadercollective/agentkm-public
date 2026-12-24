#!/usr/bin/env python3
"""CAP demonstration scorer (PREREG ``eval/packs/cap/PREREG-cap.md``) — counts only.

Reads a run root written by ``eval/tools/cap_demo.py``. A VOID run log, a rehearsal, or a run
set other than the six pre-registered runs in the pinned order is REFUSED, never scored.

Per figure and run the rows carry: ``stratum`` (A/B/C/D), the stage's own ``dclass``,
``finish_reason`` / ``stop_reason``, ``completion_tokens`` (``usage``), the raw-output runaway
detectors ``raw_degenerate`` / ``raw_drift``, and the description; ``dlang`` is labelled here
with the FC-1 production rule (``fc2_score.label_rows``). No LLM output is compared with any
other text (OI-487): only labels, classes and counts.

Readings (PREREG §6) and the decision rule K1-K4 (PREREG §7, :func:`rule`). Time is read from
the run-scoped gateway ledger (``local-only/ledger``) and is REPORT-ONLY (R-113-1): it never
enters the rule.

Usage: python eval/tools/cap_score.py --run-root DIR [--out DIR/score.json]
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fc2_score  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
PINNED_ORDER = ("v2c512a", "v2c1024a", "v2c2048a", "v2c512b", "v2c1024b", "v2c2048b")
ARMS = ("c512", "c1024", "c2048")
CONTROL = "c512"
CANDIDATES = ("c1024", "c2048")
STRATA = ("A", "B", "C", "D")
EXPECTED_LANG = {"A": "ru", "B": "ru", "C": "ru", "D": "en"}
#: K1 completion: at most this FRACTION of a population may still end at finish=length.
K1_FRACTION = 0.10
#: Partial-improvement margin (figures of stratum A), a pre-registered CONVENTION.
PARTIAL_MARGIN_A = 4


def reps(arm: str) -> tuple[str, str]:
    return f"v2{arm}a", f"v2{arm}b"


def is_length(r: dict) -> bool:
    return r.get("finish_reason") == "length"


#: Runaway members PRODUCTION acts on (they veto in K2). The raw-output detectors are wider than
#: production (the stage runs ``detect_degenerate`` on the PARSED transcription only, and the
#: figure call runs no drift detector) and are REPORT-ONLY (Fable r1 MINOR-1).
PRODUCTION_RUNAWAY = ("refused_degenerate", "finish_repetition", "stop_repetition_detected")
RAW_RUNAWAY = ("raw_detect_degenerate", "raw_incrementing_drift")


def runaway_members(r: dict) -> list[str]:
    """The closed runaway vocabulary members this figure trips (CLAUDE.md, D-IMPL-262)."""
    out = []
    if r.get("dclass") == "refused:degenerate":
        out.append("refused_degenerate")
    if r.get("finish_reason") == "repetition":
        out.append("finish_repetition")
    if r.get("stop_reason") == "repetition_detected":
        out.append("stop_repetition_detected")
    if r.get("raw_degenerate"):
        out.append("raw_detect_degenerate")
    if r.get("raw_drift"):
        out.append("raw_incrementing_drift")
    return out


def production_runaway(r: dict) -> list[str]:
    return [m for m in runaway_members(r) if m in PRODUCTION_RUNAWAY]


def cut_set(runs: dict[str, list[dict]]) -> set[str]:
    """Figures cut (finish=length) in EITHER control run: where a raise can REVEAL content.

    The UNION (Fable r2 MINOR-A): a figure cut in one 512 replicate and complete in the other
    still had its content hidden in one control run, so a guard acting on it at a higher cap may
    be the guard working; it is kept out of K3 and counted in ``new_nonaccepted_on_cut``.
    """
    ca, cb = reps(CONTROL)
    return {r["path"] for r in runs[ca] if is_length(r)} | {
        r["path"] for r in runs[cb] if is_length(r)
    }


def bars(n: dict[str, int]) -> dict[str, int]:
    total = sum(n.values())
    return {
        "K1_A_length_max": math.floor(K1_FRACTION * n["A"]),
        "K1_all_length_max": math.floor(K1_FRACTION * total),
        "partial_margin_A": PARTIAL_MARGIN_A,
    }


def _quant(values: list[Any]) -> dict[str, Any]:
    v = sorted(x for x in values if x is not None)
    if not v:
        return {"n": 0}
    return {
        "n": len(v),
        "median": statistics.median(v),
        "p90": v[min(len(v) - 1, math.ceil(0.9 * len(v)) - 1)],
        "max": v[-1],
    }


def rule(runs: dict[str, list[dict]], n: dict[str, int]) -> dict[str, Any]:
    """K1-K4 per arm (the control too, as the known-worse row) + the recommendation.

    K3 reads only the figures NOT cut in both control runs (Fable r1 MAJOR-1): on a figure the
    control cut, a raise can REVEAL content the guards then act on (an axis ladder completed past
    512 is withheld by the chart guard — the guard working, not harm). Those transitions are
    counted separately (``new_nonaccepted_on_cut``) and annotate the recommendation; they never
    turn it into ``keep``.
    """
    b = bars(n)
    cut = cut_set(runs)

    def length(run: str, s: str | None = None) -> int:
        return sum(1 for r in runs[run] if is_length(r) and (s is None or r["stratum"] == s))

    def prod_members(run: str) -> list[str]:
        return [m for r in runs[run] for m in production_runaway(r)]

    def runaway(run: str) -> int:
        return sum(1 for r in runs[run] if production_runaway(r))

    def refused(run: str) -> int:
        return sum(
            1 for r in runs[run] if r["path"] not in cut and r["dclass"].startswith("refused:")
        )

    def scaffold(run: str) -> int:
        return sum(
            1 for r in runs[run] if r["path"] not in cut and r["dclass"] == "withheld:scaffold"
        )

    def lang_ok(run: str, s: str) -> int:
        return sum(1 for r in runs[run] if r["stratum"] == s and r["dlang"] == EXPECTED_LANG[s])

    def new_nonaccepted_on_cut(x: str, y: str) -> int:
        cx = {r["path"]: r["dclass"] for r in runs[x]}
        return sum(
            1
            for r in runs[y]
            if r["path"] in cut and r["dclass"] != "accepted" and cx[r["path"]] != r["dclass"]
        )

    ca, cb = reps(CONTROL)
    ctl_runaway = max(runaway(ca), runaway(cb))
    ctl_ref = (refused(ca) + refused(cb)) / 2
    ref_noise = max(2, abs(refused(ca) - refused(cb)))
    ctl_scf = (scaffold(ca) + scaffold(cb)) / 2
    scf_noise = max(1, abs(scaffold(ca) - scaffold(cb)))
    ctl_lenA = (length(ca, "A") + length(cb, "A")) / 2

    per_arm: dict[str, dict[str, Any]] = {}
    for arm in ARMS:
        ra, rb = reps(arm)
        k1 = all(
            length(r, "A") <= b["K1_A_length_max"] and length(r) <= b["K1_all_length_max"]
            for r in (ra, rb)
        )
        k2 = all(runaway(r) <= ctl_runaway for r in (ra, rb))
        k3 = (refused(ra) + refused(rb)) / 2 <= ctl_ref + ref_noise and (
            scaffold(ra) + scaffold(rb)
        ) / 2 <= ctl_scf + scf_noise
        k4 = all(
            lang_ok(r, s) >= min(lang_ok(ca, s), lang_ok(cb, s)) - 1
            for r in (ra, rb)
            for s in STRATA
            if n.get(s)
        )
        per_arm[arm] = {
            "K1_completion": k1,
            "K2_no_new_runaway": k2,
            "K2_members_fired": sorted(set(prod_members(ra)) | set(prod_members(rb))),
            "K3_dispositions": k3,
            "K4_language": k4,
            "mean_length_A": (length(ra, "A") + length(rb, "A")) / 2,
            "new_nonaccepted_on_cut": max(
                new_nonaccepted_on_cut(ca, ra), new_nonaccepted_on_cut(cb, rb)
            ),
        }

    def flip_string(kind: str, arm: str) -> str:
        nn = per_arm[arm]["new_nonaccepted_on_cut"]
        return f"{kind}:{arm}" + (f"(guard-acted-on-revealed-content n={nn})" if nn else "")

    def failed(arm: str) -> str:
        bad = []
        for k in _KS:
            if not per_arm[arm][k]:
                tag = k.split("_")[0]
                if tag == "K2":
                    tag += "[" + ",".join(per_arm[arm]["K2_members_fired"]) + "]"
                bad.append(tag)
        return f"{arm}:" + ",".join(bad)

    full = [a for a in CANDIDATES if all(per_arm[a][k] for k in _KS)]
    if per_arm[CONTROL]["K1_completion"]:
        # the control already completes: there is nothing for a raise to fix
        rec = "keep:c512(control-completes)"
    elif full:
        rec = flip_string("flip", full[0])
    else:
        partial = [
            a
            for a in CANDIDATES
            if all(per_arm[a][k] for k in _KS[1:])
            and per_arm[a]["mean_length_A"] <= ctl_lenA - b["partial_margin_A"]
        ]
        if partial:
            best = min(partial, key=lambda a: (per_arm[a]["mean_length_A"], CAPS_ORDER[a]))
            rec = flip_string("improves-not-complete", best)
        else:
            rec = "keep:c512(" + ";".join(failed(a) for a in CANDIDATES) + ")"
    return {"per_arm": per_arm, "recommendation": rec, "cut_set_n": len(cut)}


_KS = ("K1_completion", "K2_no_new_runaway", "K3_dispositions", "K4_language")
CAPS_ORDER = {a: i for i, a in enumerate(ARMS)}


def transitions(
    runs: dict[str, list[dict]],
    x: str,
    y: str,
    *,
    only: set[str] | None = None,
    exclude: set[str] | None = None,
) -> dict[str, int]:
    cx = {r["path"]: r["dclass"] for r in runs[x]}
    keep = [
        r
        for r in runs[y]
        if (only is None or r["path"] in only) and (exclude is None or r["path"] not in exclude)
    ]
    return dict(sorted(Counter(f"{cx[r['path']]}->{r['dclass']}" for r in keep).items()))


def moved(runs: dict[str, list[dict]], x: str, y: str) -> int:
    cx = {r["path"]: r["dclass"] for r in runs[x]}
    return sum(1 for r in runs[y] if cx[r["path"]] != r["dclass"])


def ledger_time(ledger_dir: Path, run_log: dict, runs: dict[str, list[dict]]) -> dict[str, Any]:
    """REPORT-ONLY time from the run-scoped gateway ledger (latency_ms, final attempts)."""
    from km.common import gateway_ledger

    recs = [
        r
        for r in gateway_ledger.read(ledger_dir)
        if r.get("model") == "km-ocr" and r.get("final") and r.get("unit")
    ]
    out: dict[str, Any] = {
        "records_final_km_ocr": len(recs),
        "dropped_since_last_sum": sum(int(r.get("dropped_since_last") or 0) for r in recs),
        "non_ok_final": sum(1 for r in recs if r.get("outcome") != "ok"),
        "by_run": {},
    }
    for facts in run_log.get("runs", []):
        run = facts["run"]
        lo, hi = facts["epoch_start"], facts["epoch_end"] + 5.0
        mine = [r for r in recs if lo <= float(r["epoch"]) <= hi]
        fin = {r["path"]: is_length(r) for r in runs.get(run, [])}
        lat = {r["unit"]: float(r["latency_ms"]) / 1000.0 for r in mine}
        span = (
            max(float(r["epoch"]) for r in mine)
            - min(float(r["epoch"]) - float(r["latency_ms"]) / 1000.0 for r in mine)
            if mine
            else None
        )
        out["by_run"][run] = {
            "records": len(mine),
            "latency_s_all": _quant(list(lat.values())),
            "latency_s_length": _quant([v for u, v in lat.items() if fin.get(u)]),
            "latency_s_not_length": _quant([v for u, v in lat.items() if u in fin and not fin[u]]),
            "latency_s_sum": round(sum(lat.values()), 1),
            "ledger_span_s": None if span is None else round(span, 1),
        }
    return out


def score(
    rows: list[dict],
    run_log: dict,
    ledger: dict[str, Any] | None = None,
    *,
    allow_stub: bool = False,
) -> dict[str, Any]:
    if run_log.get("void"):
        raise SystemExit(f"cap_score: REFUSED — the run is VOID: {run_log['void']}")
    if run_log.get("mode") != "run":
        raise SystemExit("cap_score: REFUSED — not a demonstration run (rehearsal or other)")
    if run_log.get("llm") != "live" and not allow_stub:
        raise SystemExit("cap_score: REFUSED — not a live run (pass --allow-stub for a dry run)")
    order = [r.get("run") for r in run_log.get("runs", [])]
    if order != list(PINNED_ORDER):
        raise SystemExit(f"cap_score: REFUSED — run order {order} is not {list(PINNED_ORDER)}")
    runs: dict[str, list[dict]] = {r: [] for r in PINNED_ORDER}
    for row in rows:
        if row["run"] not in runs:
            raise SystemExit(f"cap_score: REFUSED — unexpected run {row['run']!r}")
        runs[row["run"]].append(row)
    sizes = {r: len(v) for r, v in runs.items()}
    if len(set(sizes.values())) != 1 or not sizes[PINNED_ORDER[0]]:
        raise SystemExit(f"cap_score: REFUSED — run sizes differ or are empty: {sizes}")
    n = dict(Counter(r["stratum"] for r in runs[PINNED_ORDER[0]]))
    ca, cb = reps(CONTROL)
    cut_in_control = {r["path"] for r in runs[ca] if is_length(r)} & {
        r["path"] for r in runs[cb] if is_length(r)
    }  # R5: cut in BOTH control runs
    cut_any = cut_set(runs)  # K3 exclusion / transitions split: cut in EITHER control run

    def by_s(fn: Any) -> dict[str, Any]:
        return {run: fn(v) for run, v in runs.items()}

    out: dict[str, Any] = {"n_by_stratum": dict(sorted(n.items())), "bars": bars(n)}
    out["finish|run|stratum|reason"] = by_s(
        lambda v: dict(
            sorted(Counter(f"{r['stratum']}|{r.get('finish_reason')}" for r in v).items())
        )
    )
    out["length|run"] = by_s(lambda v: sum(1 for r in v if is_length(r)))
    out["length_A|run"] = by_s(lambda v: sum(1 for r in v if is_length(r) and r["stratum"] == "A"))
    out["stop_reason|run"] = by_s(lambda v: dict(Counter(str(r.get("stop_reason")) for r in v)))
    out["runaway_any|run"] = by_s(lambda v: sum(1 for r in v if runaway_members(r)))
    out["runaway_production_any|run"] = by_s(lambda v: sum(1 for r in v if production_runaway(r)))
    out["runaway_raw_only_any|run(report-only)"] = by_s(
        lambda v: sum(1 for r in v if runaway_members(r) and not production_runaway(r))
    )
    out["n_usage_missing|run"] = by_s(
        lambda v: sum(1 for r in v if not r.get("error") and r.get("completion_tokens") is None)
    )
    out["n_call_errors|run"] = by_s(lambda v: sum(1 for r in v if r.get("error")))
    out["runaway|run|member"] = by_s(
        lambda v: dict(sorted(Counter(m for r in v for m in runaway_members(r)).items()))
    )
    out["dclass|run|stratum|class"] = by_s(
        lambda v: dict(sorted(Counter(f"{r['stratum']}|{r['dclass']}" for r in v).items()))
    )
    out["accepted_and_length|run"] = by_s(
        lambda v: sum(1 for r in v if is_length(r) and r["dclass"] == "accepted")
    )
    out["dlang|run|stratum|lang"] = by_s(
        lambda v: dict(sorted(Counter(f"{r['stratum']}|{r['dlang']}" for r in v).items()))
    )
    out["transitions"] = {
        f"{x}->{y}": transitions(runs, x, y)
        for x, y in (
            (ca, cb),
            (ca, "v2c1024a"),
            (cb, "v2c1024b"),
            (ca, "v2c2048a"),
            (cb, "v2c2048b"),
        )
    }
    pairs = ((ca, cb), (ca, "v2c1024a"), (cb, "v2c1024b"), (ca, "v2c2048a"), (cb, "v2c2048b"))
    out["transitions_cut_set"] = {
        f"{x}->{y}": transitions(runs, x, y, only=cut_any) for x, y in pairs
    }
    out["transitions_not_cut_set"] = {
        f"{x}->{y}": transitions(runs, x, y, exclude=cut_any) for x, y in pairs
    }
    out["dclass_moved|pair"] = {
        f"{x}->{y}": moved(runs, x, y)
        for x, y in (
            (ca, cb),
            (ca, "v2c1024a"),
            (cb, "v2c1024b"),
            (ca, "v2c2048a"),
            (cb, "v2c2048b"),
        )
    }
    out["completion_tokens|run|stratum"] = {
        run: {
            s: _quant([r.get("completion_tokens") for r in v if r["stratum"] == s]) for s in STRATA
        }
        | {"all": _quant([r.get("completion_tokens") for r in v])}
        for run, v in runs.items()
    }
    out["cut_in_both_control_runs"] = {
        "n": len(cut_in_control),
        "by_stratum": dict(
            sorted(Counter(r["stratum"] for r in runs[ca] if r["path"] in cut_in_control).items())
        ),
        "still_length|run": {
            run: sum(1 for r in v if r["path"] in cut_in_control and is_length(r))
            for run, v in runs.items()
        },
        "completion_tokens|run": {
            run: _quant([r.get("completion_tokens") for r in v if r["path"] in cut_in_control])
            for run, v in runs.items()
        },
    }
    out["report_only_time_gateway_ledger"] = ledger or {"absent": True}
    out["rule"] = rule(runs, n)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    ap.add_argument("--run-root", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    ap.add_argument(
        "--allow-stub", action="store_true", help="score a stub dry run (never a reading)"
    )
    a = ap.parse_args(argv)
    log = json.loads((a.run_root / "run_log.json").read_text())
    if log.get("mode") != "run":
        raise SystemExit("cap_score: REFUSED — not a demonstration run (rehearsal or other)")
    if log.get("void"):
        raise SystemExit(f"cap_score: REFUSED — the run is VOID: {log['void']}")
    rows = [
        json.loads(line)
        for line in (a.run_root / "local-only/figures.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    cfg = tomllib.loads((REPO / "km.toml").read_text(encoding="utf-8"))
    labelled = fc2_score.label_rows(rows, cfg)
    runs: dict[str, list[dict]] = {}
    for r in labelled:
        runs.setdefault(r["run"], []).append(r)
    ledger = ledger_time(a.run_root / "local-only" / "ledger", log, runs)
    out = score(labelled, log, ledger, allow_stub=a.allow_stub)
    text = json.dumps(out, indent=1, sort_keys=True, default=str)
    (a.out or a.run_root / "score.json").write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
