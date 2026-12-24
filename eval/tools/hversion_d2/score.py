"""Score the H-VERSION D2 before/after comparison (owner R-142-120; OI-303 D2 (a)) — pure, offline, deterministic.

THE DECISION (card: eval/reports/session-142/lanes/psp-hversion/kit/CARD.txt). R-142-120: the D2 bare-negation sentence
"rides the change and is checked in its before/after comparison; it is the first thing taken back out if the
comparison is worse". The two arms differ by that sentence ONLY (both on the composed candidate, the same first_class,
the same request, thinking stated off):

* ``B`` (before) = the Farsi-only arm file (``hversion_d2.drive.ARM_FILES['B']``, no D2 sentence), rendered sha ``MINUS_D2_SHA``;
* ``C`` (after)  = the shipped ``prompts/extractor/v1.md`` (Farsi + D2), rendered sha ``EXTRACTOR_PROMPT_SHA256``.

Each arm runs twice over the extraction suite (B1, B2 first; then C1, C2). The verdict:

* ``FAIL`` (take the D2 sentence out: v1.md := the Farsi-only arm's bytes, pin := MINUS_D2_SHA) — on some bar leg (en, ru, zh), C is
  worse than B beyond the leg's margin on claim f1 or modality accuracy on BOTH runs;
* ``NO READING`` (keep the commit as built, re-run only the leg(s) without a reading at the next sitting) — a bar leg
  whose two runs disagree, whose B-vs-B discordance exceeds ``D_MAX`` (re-size + re-review first), with no matched
  claim, missing or void, or a run whose header does not prove the arm (rendered sha, live adapter, thinking off,
  one engine identity);
* ``PASS`` (keep the D2 sentence; OI-303 closes on this reading) — otherwise.

Per bar test (leg x metric x run): pass when ``delta - Z_ONE * se_pair > -margin``, ``delta = metric(C_r) -
metric(B_r)``, ``se_pair = sqrt(d(C_r, B_r) / n)``. The margin is fixed from the two B runs BEFORE any C run is scored:
``margin = (Z_ONE + z_t) * sqrt(max(d(B1, B2), D_FLOOR) / n)`` (D_FLOOR = the registered 0.10) with ``z_t`` the one-sided quantile at
``0.95 ** (1 / T)``, ``T = 2 metrics x 2 runs x bar legs`` (zh modality, report-only since D-187, still counted: margins unchanged) (a neutral arm passes the whole conjunction with P >= 0.95
when the tests are independent; they share claims, so the true figure is higher). ``d(X, Y)`` is the share of the
leg's gold claims matched in exactly one of the two runs; ``n`` the leg's gold claim count. The SE is the recall-flag
paired SE, applied to the f1 and modality deltas as an approximation (imperfection ledger, CARD.txt).

REPORT-ONLY (never in the verdict; the class is ~0.065 % of minted claims, OI-303 recount, so no sample here has power
for it): per arm and run, the bare-negation class (``km.claims.polarity_norm.normalize`` -> ``empty_result``, the
instrument OI-303 counts with) and the token-only class (value_raw is exactly one of the D2 sentence's tokens), on the
suite and on the optional TARGET set (chunks drawn from the store where the class occurred; no gold); the recall of
the gold's ``negates`` claims (the risk the sentence carries: "emit nothing" over-applied to a real negated fact).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import NormalDist
from typing import Any

from km.claims import polarity_norm
from km.evalx.adapters import ExtractionPrediction
from km.evalx.goldset import ExtractionPassage
from km.evalx.scoring.extraction import _align_claims, score_extraction

ARMS = ("B", "C")
RUNS = (1, 2)
BAR_LEGS = ("en", "ru", "zh")
REPORT_LEGS = ("fa", "mixed")
METRICS = ("f1", "modality_accuracy")
#: D-187 (Fable re-review of TC-FA-4, applied to this kit): zh modality accuracy is REPORT-ONLY, as in TC-FA-4 Rev 0.5.
#: zh has 84 claims and ~40 matched; the modality swaps measured between frozen prompt versions alone fail a neutral C
#: there. The test is computed and printed (``gated: false``), never in the verdict; it IS still counted in the
#: margin's T (T = 12, so the margins do not move; D-200 comment fix).
REPORT_ONLY_TESTS: frozenset[tuple[str, str]] = frozenset({("zh", "modality_accuracy")})
#: One-sided 95 % normal quantile (the per-test lower bound).
Z_ONE = 1.6448536269514722
#: A B-vs-B discordance above this stops the leg (NO READING; re-size and re-review the card before re-running it).
D_MAX = 0.10
#: D-200 / D-206 zero-call fallback (controller: the first option): when the B phase reads d_BB above FALLBACK_D on a bar
#: leg, D2 is gated on TC-FA-4's a0a card (A0 -> A, read on en / ru / zh only) and this kit's verdict is REPORT-ONLY
#: (the kit is not decisive above d = 0.04: card C4). The margins differ: a0a's en / ru modality bars are 0.131 / 0.134,
#: so D2 modality regressions of 0.092-0.131 on en are not seen under a0a.
FALLBACK_D = 0.04
FALLBACK_LINE = "FALLBACK: D2 is gated on TC-FA-4 a0a (D-206); this kit's verdict is REPORT-ONLY"
FALLBACK_RC = 5
#: The discordance the margin is sized on is at least this — the REGISTERED value (TC-FA-4 section 2). It is NOT a
#: noise floor: at temperature 0 two B runs barely differ, but a prompt edit moves claims BOTH ways, so a margin sized
#: on d_BB alone fails a neutral arm whose d(C, B) is ~0.10+ (advisor review of Rev 0). Cost: the kit cannot see a
#: regression below the margin (about 9 / 10 / 15 points on en / ru / zh at d = 0.10).
D_FLOOR = 0.10
#: The render of the Farsi-only arm file (drive.ARM_FILES['B']) on the shipped first_class {en, ru, zh, fa} (the minus-D2 arm).
MINUS_D2_SHA = "3eed703b2ed0847697891981785204886ec11481fdcdf6688e2a0e0b60e7e5c5"
#: The tokens the D2 sentence names (prompts/extractor/v1.md, "THE VALUE FIELD CARRIES WHAT THE SOURCE ASSERTS").
D2_TOKENS = frozenset({"no", "not", "не", "нет"})

#: A run whose truncation/overflow faults exceed this share of its items is NO READING (TC-FA-4 section 3's 2 %).
PLANE_FAULT_MAX = 0.02
PASS, FAIL, NO_READING = "PASS", "FAIL", "NO READING"
#: C0: the three pairwise-different actions (EVAL.02).
ACTIONS = {
    PASS: "keep the D2 sentence in the H-VERSION bump; OI-303 closes on this reading",
    FAIL: "take the D2 sentence out: v1.md := the Farsi-only arm's bytes, EXTRACTOR_PROMPT_SHA256 := MINUS_D2_SHA, re-run the "
    "prompt pin set and the version's acceptance legs on the new candidate; OI-303 is re-noted",
    NO_READING: "the commit stays as built and nothing is decided; re-run only the leg(s) without a reading at the "
    "next sitting (after a re-size and re-review when d_BB exceeded D_MAX)",
}


@dataclass(frozen=True)
class Run:
    arm: str
    run: int
    header: dict[str, Any]
    preds: dict[str, ExtractionPrediction]
    target: dict[str, ExtractionPrediction]


def load_run(path: Path) -> Run:
    raw = json.loads(path.read_text(encoding="utf-8"))
    h = raw["header"]
    return Run(
        arm=str(h["arm"]),
        run=int(h["run"]),
        header=h,
        preds={k: ExtractionPrediction.model_validate(v) for k, v in raw["preds"].items()},
        target={
            k: ExtractionPrediction.model_validate(v) for k, v in (raw.get("target") or {}).items()
        },
    )


def margin_tests(n_bar_legs: int) -> int:
    """T for the margin factor: metrics x runs x bar legs, report-only tests INCLUDED (D-187 keeps T = 12 so the
    margins and the card's figures do not move; counting only the gated 10 would tighten en / ru by ~1 %)."""
    return len(METRICS) * len(RUNS) * n_bar_legs


def margin_factor(n_bar_legs: int) -> float:
    """``Z_ONE + z_t``: the margin in SE units, so a neutral arm passes all ``T`` tests with P >= 0.95."""
    t = margin_tests(n_bar_legs)
    return Z_ONE + NormalDist().inv_cdf(0.95 ** (1.0 / t))


def _leg_items(gold: Sequence[ExtractionPassage], leg: str) -> list[ExtractionPassage]:
    return [p for p in gold if p.language == leg]


def _flags(
    items: Sequence[ExtractionPassage], preds: Mapping[str, ExtractionPrediction]
) -> list[int]:
    """One 0/1 per gold claim (in gold order): matched by this run's predictions (the scorer's own alignment)."""
    out: list[int] = []
    empty = ExtractionPrediction(entities=[], relations=[], claims=[])
    for p in items:
        hit = {
            id(g) for g, _pred in _align_claims(p.claims, preds.get(p.id, empty).claims, p.language)
        }
        out.extend(1 if id(g) in hit else 0 for g in p.claims)
    return out


def discordance(a: Sequence[int], b: Sequence[int]) -> float:
    if len(a) != len(b):
        raise ValueError("discordance over different claim sets")
    return sum(x != y for x, y in zip(a, b, strict=True)) / len(a) if a else 0.0


def _metrics(
    items: Sequence[ExtractionPassage], preds: Mapping[str, ExtractionPrediction]
) -> dict[str, float]:
    m = score_extraction(list(items), dict(preds)).metrics
    return {k: float(m[k]) for k in METRICS if k in m}


def bare_negation_counts(
    preds: Mapping[str, ExtractionPrediction], languages: Mapping[str, str]
) -> dict[str, int]:
    claims = 0
    empty_result = 0
    token_only = 0
    for item_id in sorted(preds):
        lang = languages.get(item_id)
        for c in preds[item_id].claims:
            claims += 1
            d = polarity_norm.normalize(c.value_type, c.polarity, c.value_raw, language=lang)
            empty_result += int(d.reason == "empty_result")
            token_only += int(" ".join(c.value_raw.split()).casefold() in D2_TOKENS)
    return {"claims": claims, "empty_result": empty_result, "token_only": token_only}


def _negates_recall(
    items: Sequence[ExtractionPassage], preds: Mapping[str, ExtractionPrediction]
) -> dict[str, int]:
    gold_neg = matched = 0
    empty = ExtractionPrediction(entities=[], relations=[], claims=[])
    for p in items:
        hit = {
            id(g) for g, _pred in _align_claims(p.claims, preds.get(p.id, empty).claims, p.language)
        }
        for g in p.claims:
            if g.polarity == "negates":
                gold_neg += 1
                matched += int(id(g) in hit)
    return {"gold_negates": gold_neg, "matched": matched}


def header_problems(
    runs: Mapping[tuple[str, int], Run], expect_sha: Mapping[str, str], gold_hash: str
) -> list[str]:
    """Everything that makes a run unusable as its arm: refused before any metric is read (EVAL.25, PLANE.24)."""
    out: list[str] = []
    identities: set[str] = set()
    for (arm, run), r in sorted(runs.items()):
        h = r.header
        tag = f"{arm}{run}"
        if (r.arm, r.run) != (arm, run):
            out.append(f"{tag}: the file says arm {r.arm} run {r.run}")
        if h.get("adapter_kind") != "live":
            out.append(f"{tag}: adapter_kind {h.get('adapter_kind')!r} is not 'live' (EVAL.25)")
        if h.get("rendered_sha256") != expect_sha[arm]:
            out.append(
                f"{tag}: rendered prompt sha {h.get('rendered_sha256')} != {expect_sha[arm]}"
            )
        if h.get("thinking") != "false":
            out.append(
                f"{tag}: the extract body states thinking {h.get('thinking')!r}, not 'false' (OI-798)"
            )
        if h.get("gold_content_hash") != gold_hash:
            out.append(f"{tag}: gold content hash {h.get('gold_content_hash')} != {gold_hash}")
        start, end = h.get("identity_start"), h.get("identity_end")
        unread = isinstance(start, dict) and any(v is None for v in start.values())
        if not start or start != end or unread:
            out.append(
                f"{tag}: engine identity changed inside the run or was not read (VOID; PLANE.24)"
            )
        identities.add(json.dumps(start, sort_keys=True))
        ctr = h.get("extract_counters")
        if not isinstance(ctr, dict):
            out.append(
                f"{tag}: the run recorded no extract counters (a plane fault would read as missing claims)"
            )
        elif not isinstance(h.get("truncations_by_item"), dict):
            out.append(
                f"{tag}: extract counters without truncations_by_item (review n1: the per-leg fault count reads it)"
            )
        elif "truncation_failures" not in ctr:
            out.append(
                f"{tag}: the extract counters carry no truncation_failures (cannot show the run fault-free)"
            )
        else:
            faults = int(ctr["truncation_failures"])
            items = int(h.get("items") or 0)
            if items <= 0 or faults > PLANE_FAULT_MAX * items:
                out.append(
                    f"{tag}: {faults} truncation/overflow fault(s) over {items} item(s) exceed {PLANE_FAULT_MAX:.0%} "
                    "(a plane fault, never a quality reading: ING.16; re-run when the plane is back)"
                )
        if h.get("errors", 0):
            out.append(
                f"{tag}: {h['errors']} item(s) ended in a plane error (re-run when the plane is back)"
            )
    if len(identities) > 1:
        out.append("the four runs did not run on one engine identity (VOID)")
    return out


def leg_reading(
    items: Sequence[ExtractionPassage],
    runs: Mapping[tuple[str, int], Run],
    factor: float,
    leg_name: str,
) -> dict[str, Any]:
    flags = {key: _flags(items, r.preds) for key, r in runs.items()}
    n = len(flags[("B", 1)])
    out: dict[str, Any] = {"items": len(items), "claims": n}
    if n == 0:
        return {**out, "verdict": NO_READING, "why": "no gold claims"}
    # review m6: plane faults per leg on its own suite items (a run-wide share can hide a leg's)
    ids = {p.id for p in items}
    for (arm, r), run in sorted(runs.items()):
        by_item = run.header.get("truncations_by_item") or {}
        hit = sum(1 for i, v in by_item.items() if i in ids and int(v) > 0)
        if hit > PLANE_FAULT_MAX * len(items):
            return {
                **out,
                "verdict": NO_READING,
                "why": f"{arm}{r}: {hit} of {len(items)} item(s) of this leg hit a truncation/overflow (ING.16; re-run)",
            }
    d_bb = discordance(flags[("B", 1)], flags[("B", 2)])
    out["d_BB"] = round(d_bb, 6)
    if d_bb > D_MAX:
        return {
            **out,
            "verdict": NO_READING,
            "why": f"d_BB {d_bb:.4f} > {D_MAX}: re-size and re-review first",
        }
    margin = factor * math.sqrt(max(d_bb, D_FLOOR) / n)
    out["margin"] = round(margin, 6)
    per_run: dict[str, Any] = {}
    run_verdicts = []
    for r in RUNS:
        b, c = runs[("B", r)], runs[("C", r)]
        mb, mc = _metrics(items, b.preds), _metrics(items, c.preds)
        se = math.sqrt(discordance(flags[("C", r)], flags[("B", r)]) / n)
        tests: dict[str, Any] = {}
        failed = False
        undefined: list[str] = []
        for metric in METRICS:
            gated = (leg_name, metric) not in REPORT_ONLY_TESTS
            if metric not in mb or metric not in mc:
                # D-200: an undefined metric (no matched claim) never decides the leg by itself: a report-only one is
                # skipped; a gated one is a NO READING for this run unless another gated test FAILs (FAIL dominates)
                tests[metric] = {"defined": False, "gated": gated}
                if gated:
                    undefined.append(metric)
                continue
            delta = mc[metric] - mb[metric]
            bound = delta - Z_ONE * se
            passed = bound > -margin
            if gated and not passed:
                failed = True
            tests[metric] = {
                "B": round(mb[metric], 6),
                "C": round(mc[metric], 6),
                "delta": round(delta, 6),
                "lower_bound": round(bound, 6),
                "pass": passed,
                "gated": gated,
                "defined": True,
            }
        verdict_r = FAIL if failed else (NO_READING if undefined else PASS)
        per_run[str(r)] = {"se_pair": round(se, 6), "tests": tests, "verdict": verdict_r}
        if verdict_r == NO_READING:
            per_run[str(r)]["why"] = f"{', '.join(undefined)} not defined (no matched claim)"
        run_verdicts.append(verdict_r)
    out["runs"] = per_run
    if run_verdicts[0] != run_verdicts[1]:
        return {**out, "verdict": NO_READING, "why": "the two runs disagree"}
    if run_verdicts[0] == NO_READING:
        return {**out, "verdict": NO_READING, "why": per_run["1"].get("why", "no reading")}
    return {**out, "verdict": run_verdicts[0]}


def reading(
    gold: Sequence[ExtractionPassage],
    runs: Mapping[tuple[str, int], Run],
    *,
    expect_sha: Mapping[str, str],
    gold_hash: str,
) -> dict[str, Any]:
    if expect_sha["B"] == expect_sha["C"]:
        return {
            "verdict": NO_READING,
            "action": ACTIONS[NO_READING],
            "why": "the two arms render to ONE sha: there is no D2 difference to read",
        }
    missing = [f"{a}{r}" for a in ARMS for r in RUNS if (a, r) not in runs]
    if missing:
        return {
            "verdict": NO_READING,
            "action": ACTIONS[NO_READING],
            "why": f"missing run(s): {', '.join(missing)}",
        }
    problems = header_problems(runs, expect_sha, gold_hash)
    if problems:
        return {
            "verdict": NO_READING,
            "action": ACTIONS[NO_READING],
            "why": "a run header refuses",
            "problems": problems,
        }
    bar_legs = [leg for leg in BAR_LEGS if _leg_items(gold, leg)]
    factor = margin_factor(len(bar_legs))
    legs = {leg: leg_reading(_leg_items(gold, leg), runs, factor, leg) for leg in bar_legs}
    verdicts = [v["verdict"] for v in legs.values()]
    verdict = (
        FAIL if FAIL in verdicts else (NO_READING if NO_READING in verdicts or not legs else PASS)
    )
    languages = {p.id: p.language for p in gold}
    report: dict[str, Any] = {}
    for (arm, run), r in sorted(runs.items()):
        tlang = {k: str(r.header.get("target_languages", {}).get(k, "")) or "" for k in r.target}
        report[f"{arm}{run}"] = {
            "suite": bare_negation_counts(r.preds, languages),
            "target": bare_negation_counts(r.target, tlang) if r.target else None,
            "negates_recall": _negates_recall(gold, r.preds),
            "report_legs": {
                leg: _metrics(_leg_items(gold, leg), r.preds)
                for leg in REPORT_LEGS
                if _leg_items(gold, leg)
            },
        }
    fallback = any(float(v.get("d_BB", 0.0)) > FALLBACK_D for v in legs.values())
    extra: dict[str, Any] = (
        {"verdict_report_only": True, "fallback_note": FALLBACK_LINE} if fallback else {}
    )
    return {
        **extra,
        "fallback": fallback,
        "verdict": verdict,
        "action": ACTIONS[verdict],
        "margin_factor": round(factor, 6),
        "bar_legs": legs,
        "report_only": report,
    }


def b_phase(gold: Sequence[ExtractionPassage], b1: Run, b2: Run) -> dict[str, Any]:
    """Read BEFORE any C run is spent: d_BB and the fixed margin per bar leg. A leg above D_MAX stops the kit (exit 4
    in :func:`main`): C is not run on a sitting whose B noise would make the margins meaningless (re-size first)."""
    legs = [leg for leg in BAR_LEGS if _leg_items(gold, leg)]
    factor = margin_factor(len(legs))
    out: dict[str, Any] = {"margin_factor": round(factor, 6), "legs": {}}
    for leg in legs:
        items = _leg_items(gold, leg)
        f1, f2 = _flags(items, b1.preds), _flags(items, b2.preds)
        d = discordance(f1, f2)
        out["legs"][leg] = {
            "claims": len(f1),
            "d_BB": round(d, 6),
            "margin": round(factor * math.sqrt(max(d, D_FLOOR) / len(f1)), 6) if f1 else None,
            "stop": d > D_MAX,
            "fallback": d > FALLBACK_D,
        }
    out["stop"] = any(v["stop"] for v in out["legs"].values())
    out["fallback"] = any(v["fallback"] for v in out["legs"].values())
    return out


def b_phase_lines(res_b: Mapping[str, Any]) -> list[str]:
    """The B phase's fallback line (D-206), printed before C is run."""
    return [FALLBACK_LINE] if res_b.get("fallback") else []


def verdict_lines(res: Mapping[str, Any], sha: str, out: Path) -> tuple[list[str], int]:
    """The verdict line(s) and exit code: under the fallback the verdict is marked REPORT-ONLY and the rc is
    FALLBACK_RC (D2 is decided by TC-FA-4's a0a card, not here)."""
    if res.get("verdict_report_only"):
        return [
            FALLBACK_LINE,
            f"verdict={res['verdict']} (REPORT-ONLY: d_BB above {FALLBACK_D} on a bar leg) sha256={sha} out={out}",
        ], FALLBACK_RC
    return [f"verdict={res['verdict']} sha256={sha} out={out}"], {PASS: 0, FAIL: 3, NO_READING: 4}[
        str(res["verdict"])
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Score the H-VERSION D2 before/after comparison (R-142-120)."
    )
    ap.add_argument("--gold-root", type=Path, required=True)
    ap.add_argument(
        "--runs",
        type=Path,
        nargs="+",
        required=True,
        help="the four run files (B1 B2 C1 C2), or B1 B2 with --b-only",
    )
    ap.add_argument(
        "--b-only", action="store_true", help="read d_BB and the margins only (before C is run)"
    )
    ap.add_argument(
        "--expect-c-sha",
        required=True,
        help="km.claims.prompt.EXTRACTOR_PROMPT_SHA256 of the candidate",
    )
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    from km.evalx.goldset import load_suite

    suite = load_suite(a.gold_root, "extraction")
    gold = [p for p in suite.items if isinstance(p, ExtractionPassage)]
    runs = {(r.arm, r.run): r for r in (load_run(p) for p in a.runs)}
    if a.b_only:
        if set(runs) != {("B", 1), ("B", 2)}:
            print("REFUSE: --b-only reads exactly B1 and B2", file=sys.stderr)
            return 2
        probs = header_problems(
            runs, {"B": MINUS_D2_SHA, "C": a.expect_c_sha}, suite.manifest.content_hash
        )
        res_b = {"problems": probs, **b_phase(gold, runs[("B", 1)], runs[("B", 2)])}
        a.out.write_text(json.dumps(res_b, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        for line in b_phase_lines(res_b):
            print(line)
        print(f"b-phase stop={res_b['stop']} problems={len(probs)} out={a.out}")
        return 4 if (res_b["stop"] or probs) else 0
    res = reading(
        gold,
        runs,
        expect_sha={"B": MINUS_D2_SHA, "C": a.expect_c_sha},
        gold_hash=suite.manifest.content_hash,
    )
    text = json.dumps(res, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    a.out.write_text(text, encoding="utf-8")
    lines, rc = verdict_lines(res, hashlib.sha256(text.encode()).hexdigest(), a.out)
    for line in lines:
        print(line)
    return rc


if __name__ == "__main__":
    sys.exit(main())
