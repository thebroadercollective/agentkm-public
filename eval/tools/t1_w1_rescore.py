#!/usr/bin/env python3
"""OI-686 Track B step B4 — the W1 T1 RE-SCORER. REPORT-ONLY: it writes no gate row and decides nothing.

PLAN-r7 section 7 B4 (eval/reports/session-131/d1p/PLAN-r7.txt): "the W1 T1 re-scorer (policy G alignment, f1_lower on
tiers 1-2) ... and the predictions file persisted beside the report (lane T design defect)". Design: lane T PLAN row
T.1 (b) (eval/reports/session-109/lanes/t/PLAN.txt), with ONE departure named here: the sides are built EXACTLY as the
FM-G pack (PREREG-w1-matcher revision 3) builds them — fact_match_c0.draw_g._gold_row / _pred_row through
fact_match_c0.scoring.side, the quote LOCATED in the passage, never the stored offsets — so the instrument this scorer
runs is byte for byte the one the FM-G read calibrates (pinned by test: every drawn pair's verdict here equals its
stratum in the pack of record).

Per passage: the gold claims and one rep's predicted claims are aligned by km.claims.fact_match.align under the SHIPPED
policy G with NO embedder. Per cell (source_type/language), per language (_lang/<l>) and suite (_suite):
  f1_lower                MATCH only; UNDECIDED counts as unmatched (invariant 4, split over merge) — the
                          governing-CANDIDATE metric of R-108-9 (tiers 1-2); it governs nothing until the owner's G pin,
                          the R-108-9 packet and sign-off (PLAN-r7 B3-B6), and the T1 WRITE is post-W9 (PW1)
  f1_upper_REPORT_ONLY    MATCH + UNDECIDED (fact_match.Bounds: arm-blind, never a recall reading)
  undecided_share_of_aligned, modality_accuracy_on_match (diagonal / MATCH pairs of THIS alignment), decided_by counts
Refusals (exit 2, nothing written): a policy other than G; a judge (policy G refuses tier 3 — R-108-9 (b)); a PINNED
band (its cosines would need the text embedder, a model call this tool never makes); predictions for a passage the gold
does not carry; a non-empty --out.
Outputs (--out DIR): report.json (sorted keys, byte-deterministic) and predictions.jsonl — a byte copy of the input
predictions, its sha256 in the report (the persisted-predictions requirement).
The report records module_pin {path, sha256} and the sha256 of every file that pin names (default
eval/packs/fact-match/module-pin-r3.json, PREREG r3 §1) plus the scorer's own files.
Usage: PYTHONPATH=src:eval/tools python eval/tools/t1_w1_rescore.py --predictions P.jsonl --out DIR [--module-pin PIN]
Zero model calls; no DB connection (the gold loader imports km.evalx.runner, which imports km.common.db, but nothing
connects — tests/unit/eval_tools/test_t1_w1_rescore.py::test_cli_runs_with_no_network_and_a_dead_dsn).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fact_match_c0 import draw_g, scoring  # noqa: E402

from km.claims import fact_match as fm  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
SCORER_ID = "w1-policy-G-tiers12-v1"
STATUS = "REPORT-ONLY — NOT A GATE ROW (OI-686 Track B B4; the T1 write is post-W9, PW1)"


class RescoreRefused(RuntimeError):
    pass


@dataclass(frozen=True)
class Passage:
    """The fields the scorer reads off a gold item (km.evalx.goldset items carry the same names)."""

    id: str
    language: str
    source_type: str
    text: str
    claims: list[Any] = field(default_factory=list)


def load_gold() -> Any:
    return draw_g._gold()


def policy_g() -> fm.Policy:
    return fm.load_policies()["G"]


def load_predictions(path: Path) -> dict[int, dict[str, list[dict]]]:
    """rep -> passage id -> predicted claim dicts (the FM-G predictions shape: one JSON line per (pid, rep))."""
    out: dict[int, dict[str, list[dict]]] = defaultdict(dict)
    for ln in Path(path).read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        r = json.loads(ln)
        rep, pid = int(r["rep"]), str(r["pid"])
        if pid in out[rep]:
            raise RescoreRefused(f"predictions: passage {pid} appears twice in rep {rep}")
        out[rep][pid] = list(r.get("claims") or [])
    return dict(out)


def _check_policy(policy: fm.Policy) -> None:
    if policy.id != "G":
        raise RescoreRefused(f"the W1 T1 re-scorer runs policy G only (got {policy.id!r})")
    for comp, band in (("attribute", policy.attribute_band), ("entity", policy.entity_band)):
        if band.pinned:
            raise RescoreRefused(
                f"policy G has a pinned {comp} band (hi {band.hi}, lo {band.lo}): its cosines need the text embedder "
                "(a model call) — this re-scorer never makes one"
            )


def _gold_dict(c: Any) -> dict:
    return {
        "entity_surface": c.entity_surface,
        "attribute_surface": c.attribute_surface,
        "value_raw": c.value_raw,
        "modality": c.modality,
        "quote": c.span.quote,
    }


def _gside(d: Mapping[str, Any], rid: str) -> fm.Side:
    return scoring.side(
        {
            "id": rid,
            "entity": d.get("entity_surface") or "",
            "attribute": d.get("attribute_surface") or "",
            "value_raw": d.get("value_raw") or "",
            "quote": d.get("quote") or "",
            "producer": "gold",
        }
    )


def _pside(d: Mapping[str, Any], rid: str) -> fm.Side:
    return scoring.side(draw_g._pred_row(dict(d), rid))


def pair_verdict(
    item: Any, gold_index: int, pred: Mapping[str, Any], policy: fm.Policy
) -> fm.PairVerdict:
    """ONE pair's verdict, built the way the FM-G draw builds it (draw_g._gold_row / _pred_row + scoring.side)."""
    _check_policy(policy)
    a = scoring.side(draw_g._gold_row(item.claims[gold_index], f"gold:{item.id}:{gold_index}"))
    return fm.match_pair(a, _pside(pred, "pred"), policy=policy, text=item.text)


def _prf(m: int, npred: int, ngold: int) -> float:
    if npred == 0 and ngold == 0:
        return 1.0
    p = m / npred if npred else 0.0
    r = m / ngold if ngold else 0.0
    return round(2 * p * r / (p + r), 4) if p + r else 0.0


def _finish(t: Mapping[str, Counter]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for k in sorted(t):
        c = t[k]
        lo, up = c["lower"], c["upper"]
        out[k] = {
            "gold": c["gold"],
            "pred": c["pred"],
            "lower": lo,
            "upper": up,
            "mod_diag": c["mod_diag"],
            "decided_by": {d[4:]: n for d, n in sorted(c.items()) if d.startswith("dec_")},
            "f1_lower": _prf(lo, c["pred"], c["gold"]),
            "f1_upper_REPORT_ONLY": _prf(up, c["pred"], c["gold"]),
            "undecided_share_of_aligned": round((up - lo) / up, 4) if up else None,
            "modality_accuracy_on_match": round(c["mod_diag"] / lo, 4) if lo else None,
        }
    return out


def score_sides(
    passages: Sequence[Any],
    gold_rows: Mapping[str, Sequence[Mapping[str, Any]]],
    pred_rows: Mapping[str, Sequence[Mapping[str, Any]]],
    policy: fm.Policy,
) -> dict[str, dict]:
    """Align per passage and tally per cell / language / suite. ``gold_rows`` / ``pred_rows``: passage id -> claim dicts."""
    _check_policy(policy)
    known = {p.id for p in passages}
    unknown = sorted(set(pred_rows) - known)
    if unknown:
        raise RescoreRefused(
            f"predictions name {len(unknown)} unknown passage id(s), e.g. {unknown[0]!r}"
        )
    t: dict[str, Counter] = defaultdict(Counter)
    for ps in passages:
        g = list(gold_rows.get(ps.id, []))
        p = list(pred_rows.get(ps.id, []))
        res = fm.align(
            [_gside(x, f"gold:{ps.id}:{i}") for i, x in enumerate(g)],
            [_pside(x, f"pred:{ps.id}:{i}") for i, x in enumerate(p)],
            policy=policy,
            text=ps.text,
            embedder=None,
        )
        mod = sum(
            1
            for gi, pi, v in res.pairs
            if v.verdict == "MATCH" and g[gi].get("modality") == p[pi].get("modality")
        )
        dec = Counter(v.decided_by for _g, _p, v in res.pairs)
        for k in (f"{ps.source_type}/{ps.language}", f"_lang/{ps.language}", "_suite"):
            t[k]["lower"] += res.bounds.match_lower
            t[k]["upper"] += res.bounds.match_upper
            t[k]["gold"] += res.bounds.n_gold
            t[k]["pred"] += res.bounds.n_pred
            t[k]["mod_diag"] += mod
            for d, n in dec.items():
                t[k][f"dec_{d}"] += n
    return _finish(t)


def score_rep(
    items: Sequence[Any], preds: Mapping[str, Sequence[Mapping[str, Any]]], policy: fm.Policy
) -> dict:
    """One rep's predictions against the gold items (every passage scored; a passage with no prediction has 0 preds)."""
    gold = {it.id: [_gold_dict(c) for c in it.claims] for it in items}
    return score_sides(items, gold, preds, policy)


def _mean(reps: Iterable[dict[str, dict]]) -> dict[str, dict]:
    rs = list(reps)
    keys = sorted(set().union(*(r.keys() for r in rs)))
    out: dict[str, dict] = {}
    for k in keys:
        vals = [r[k] for r in rs if k in r]
        out[k] = {
            m: round(sum(v[m] for v in vals) / len(vals), 4)
            for m in ("f1_lower", "f1_upper_REPORT_ONLY")
        }
        out[k]["n_reps"] = len(vals)
    return out


def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


#: PREREG r3 §1 / §0 G3: the instrument = the files this pin names (fact_match_c0/pins.py format). The report records the
#: sha256 of EVERY file the pin lists (Fable r1 on lane TRACKB2, MAJOR-1 (ii)), so the K1-K5 writer can refuse a report
#: scored by another instrument.
DEFAULT_MODULE_PIN = REPO / "eval/packs/fact-match/module-pin-r3.json"
_EXTRA_MODULES = (
    "eval/tools/fact_match_c0/scoring.py",
    "eval/tools/fact_match_c0/draw_g.py",
    "eval/tools/t1_w1_rescore.py",
)


def pinned_files(module_pin: Path) -> list[str]:
    d = json.loads(Path(module_pin).read_text(encoding="utf-8"))
    files = d.get("files")
    if not isinstance(files, dict) or not files:
        raise RescoreRefused(f"module pin {module_pin}: no 'files' table")
    return sorted(str(k) for k in files)


def _rel(p: Path) -> str:
    p = Path(p).resolve()
    return str(p.relative_to(REPO)) if p.is_relative_to(REPO) else str(p)


def build_report(predictions: Path, module_pin: Path = DEFAULT_MODULE_PIN) -> dict:
    pol = policy_g()
    _check_policy(pol)
    gold = load_gold()
    preds = load_predictions(predictions)
    reps = {str(r): score_rep(gold.items, preds[r], pol) for r in sorted(preds)}
    lex = fm.load_lexicon()
    return {
        "status": STATUS,
        "report_only": True,
        "scorer": SCORER_ID,
        "policy": {
            "id": pol.id,
            "sha256": pol.sha256,
            "bands_pinned": pol.attribute_band.pinned and pol.entity_band.pinned,
            "required": sorted(pol.required),
            "tier3": "refused (R-108-9 (b))",
        },
        "lexicon_sha256": lex.sha256,
        "embedder_root": None,
        "inputs": {
            "gold_content_hash": gold.manifest.content_hash,
            "predictions": "predictions.jsonl (byte copy of the input, beside this report)",
            "predictions_sha256": _sha(predictions),
        },
        "module_pin": {"path": _rel(module_pin), "sha256": _sha(module_pin)},
        "module_sha": {
            p: _sha(REPO / p) for p in sorted({*pinned_files(module_pin), *_EXTRA_MODULES})
        },
        "reps": reps,
        "mean_over_reps": _mean(reps.values()),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--predictions", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--module-pin", type=Path, default=DEFAULT_MODULE_PIN)
    a = ap.parse_args(argv)
    try:
        if a.out.exists() and any(a.out.iterdir()):
            raise RescoreRefused(f"{a.out} exists and is not empty (never overwrites a report)")
        rep = build_report(a.predictions, a.module_pin)
    except RescoreRefused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    a.out.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(a.predictions, a.out / "predictions.jsonl")
    (a.out / "report.json").write_text(
        json.dumps(rep, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    s = rep["mean_over_reps"]
    print(f"T1-W1 {STATUS}")
    print(
        f"T1-W1 scorer {SCORER_ID} policy G sha {rep['policy']['sha256'][:16]} bands_pinned {rep['policy']['bands_pinned']}"
    )
    for k in ("_suite", "_lang/en", "_lang/ru", "_lang/zh", "_lang/mixed"):
        if k in s:
            print(
                f"T1-W1 mean_over_reps {k} f1_lower {s[k]['f1_lower']} f1_upper(RO) {s[k]['f1_upper_REPORT_ONLY']} "
                f"n_reps {s[k]['n_reps']}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
