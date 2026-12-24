"""OI-433 L17 kit item (5): the SCORER for the card's verdict and its report-only lines (session 142, lane
s142-l17kit; card eval/reports/session-142/lanes/l17kit/L17-CARD.txt; r3 = the Fable FULL review folds, D-180).

    python eval/tools/oi433_l17/verdict.py score --run-root <dir> --private <dir> --params <frozen params.json>
        [--manifest eval/real/corpus/manifest.json] [--out <file>]
    python eval/tools/oi433_l17/verdict.py simulate --params <params.json> --out <file>   # C4 / EVAL.09, report
    python eval/tools/oi433_l17/verdict.py preflight --run-root <dir> --params <params.json> [--list-exhausted]
        # MINOR-4 + D-190 MAJOR-3: the widening decision after each replay — exit 0 stop, 1 widen, 2 NO READING declared

It reads (never writes) the replay's key and counts and the audited, collected answers; it calls no model and opens no
database. Thresholds come ONLY from the frozen params file (EVAL.26 / EVAL.29: no literal in code); it refuses to run
without one or with a field missing.

ORDER (each step decides before the next is read):
  1. SAFETY — the replay's safety_defects > 0: ``SAFETY DEFECT`` — not a verdict; a build defect: STOP, file it.
  2. NO READING — a capture incomplete or a page not self-checked; a floor unmet (judged IN, judged MERGED-BODY); an
     IN table unrated; cannot_judge above ``cannot_judge_max``; C3 the planted labels (R1 + R2 pooled) detected below
     ``plant_detect_min`` or fewer than ``plant_min_n`` plants (a plant read ``right`` is a miss); C4 VERDICT STABILITY
     — the PASS / FAIL reading of the R2 wave (a FULL re-rating) differs from R1's.
  3. PASS — (a) grid worse than legacy on <= ``worse_max_share`` of the judged IN tables, (b) grid better than legacy
     on >= ``better_min_share_merged`` of the judged MERGED-BODY tables, AND (c) WRONG FILL: the grid view's label read
     ``wrong`` on a COVERED row (a label row that is not its group's own row; key-side) on <= ``wrong_fill_max_share``
     of the judged merged-body tables the grid wrote. PASS also requires (d) SCANS: terms (a), (b), (c) hold on the
     scanned stratum alone in R1. Fewer than ``scanned_merged_min`` judged scanned merged-body tables the grid wrote
     -> NO READING. Pooled terms pass and (d) fails -> FAIL (D-207 MAJOR-B). The R2 reading of C4 is the same rule
     (terms (a)-(d)), so a scan-only harm reads FAIL, never NO READING through the stability check; the (d) minimum is
     read on R1 only.
  4. FAIL — otherwise. A FAIL on (c) alone with the align arm passing (a) and (b) is printed ``ALIGN-ONLY`` (the card's
     FAIL action files the redesign row as align-only).
Per table and arm, ERRORS = own-row wrong / missing labels + covered-row wrong / missing labels + misplaced value cells
of the view the arm was shown in (the components are printed per arm, own and covered apart); an arm is better / same
/ worse than legacy by its errors. Arms that rendered the same table (after the C1 fold) shared ONE view, so a table that
fell back to the legacy writer is "same" by construction. DENOMINATORS are the IN tables by the key; a fallback is never
dropped. The worse tables' mechanism classes are REPORT lines (MINOR-3: a term that cannot fail is not a term).

Every figure line carries the FALLBACK RATE beside it (:func:`figure`). Per-language counts are REPORT-ONLY (R-142-167):
the verdict never reads a language (pinned: permuting the language labels changes no verdict line).
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from km.common.jsonl import jsonl_lines

PARAM_KEYS = (
    "floor_in_min",
    "floor_merged_min",
    "worse_max_share",
    "better_min_share_merged",
    "wrong_fill_max_share",
    "plant_detect_min",
    "plant_min_n",
    "cannot_judge_max",
    "scanned_merged_min",
)
CAUSES = ("span_clipped", "fill_repetition", "model_span")
COMPONENTS = ("own_wrong", "own_missing", "covered_wrong", "covered_missing", "misplaced")


def load_params(path: Path | None) -> dict[str, float]:
    if path is None or not path.is_file():
        raise SystemExit(
            "REFUSE: no frozen params file (the thresholds are the PREREG's, never a code default)"
        )
    return load_params_dict(json.loads(path.read_text(encoding="utf-8")))


def load_params_dict(p: dict[str, Any]) -> dict[str, float]:
    missing = [k for k in PARAM_KEYS if k not in p]
    if missing:
        raise SystemExit(f"REFUSE: params file lacks {missing}")
    return {k: float(p[k]) for k in PARAM_KEYS}


def compare(e_arm: int, e_legacy: int) -> str:
    return "better" if e_arm < e_legacy else "worse" if e_arm > e_legacy else "same"


def errors(e: dict[str, int]) -> int:
    return sum(int(e.get(k, 0)) for k in COMPONENTS)


def fallback_reason(keys: list[str]) -> str | None:
    """The grid arm's guard reason for a table it gave to the legacy writer (None = written by the grid writer)."""
    for k in keys:
        if k.startswith("legacy_") and k not in ("legacy_span_clipped", "legacy_rect_if_unclipped"):
            return k[len("legacy_") :]
    return None


def cause_of(t: dict[str, Any], v_align: str) -> str:
    """REPORT-ONLY mechanism class of a grid table read worse than legacy (from the key): a clipped span; the fill (the
    align-only arm, same grid without repetition, is not worse); else the layout the emission's spans dictate."""
    if "grid_span_clipped" in t["keys"]["grid"]:
        return "span_clipped"
    if v_align != "worse":
        return "fill_repetition"
    return "model_span"


def figure(name: str, k: int, n: int, fb: Counter[str]) -> str:
    """ONE formatter for every figure: the fallback rate beside it."""
    fbn = sum(fb.values())
    reasons = ", ".join(f"{r} {c}" for r, c in sorted(fb.items())) or "none"
    return f"{name}: {k} of {n}  [fallback {fbn} of {n}: {reasons}]"


def per_table(tables: list[dict], answers: dict[str, dict]) -> list[dict]:
    out = []
    for t in sorted(tables, key=lambda x: x["table_id"]):
        a = answers.get(t["table_id"])
        fb = fallback_reason(t["keys"]["grid"])
        row: dict[str, Any] = {
            "table_id": t["table_id"],
            "document": t.get("sha256") or str(t["table_id"]).split("-p")[0],
            "page": t.get("page"),
            "scan_kind": t.get("scan_kind", "scanned"),
            "merged_body": bool(t["merged_body"]),
            "fallback": fb,
            "grid_wrote": fb is None and "grid" in t["keys"]["grid"],
            "filled_rows": len(t.get("covered_rows") or []),
            "language": t.get("language", "und"),
            "stratum": t.get("stratum", "scanned"),
            "rated": a is not None,
            "judged": a is not None and not a["cannot_judge"],
        }
        if row["judged"]:
            assert a is not None
            comp = {
                arm: {k: int(a["arms"][arm].get(k, 0)) for k in COMPONENTS}
                for arm in ("legacy", "align", "grid")
            }
            e = {arm: errors(comp[arm]) for arm in comp}
            row["components"] = comp
            row["errors"] = e
            row["grid"] = compare(e["grid"], e["legacy"])
            row["align"] = compare(e["align"], e["legacy"])
            row["wrong_fill"] = comp["grid"]["covered_wrong"] > 0
            pl = a.get("planted")
            if pl is not None:  # MAJOR-2: a plant read `right` is a miss, whatever the base read
                row["planted_detected"] = pl.get("planted_view") in ("wrong", "missing")
            if row["grid"] == "worse":
                row["cause"] = cause_of(t, row["align"])
        out.append(row)
    return out


def _fb(rows: list[dict]) -> Counter[str]:
    return Counter(r["fallback"] for r in rows if r["fallback"])


def terms(rows: list[dict], params: dict[str, float], arm: str = "grid") -> dict[str, bool]:
    """The PASS terms (a) (b) (c) for one arm over the judged tables."""
    judged = [r for r in rows if r["judged"]]
    mb = [r for r in judged if r["merged_body"]]
    worse = [r for r in judged if r[arm] == "worse"]
    better_mb = [r for r in mb if r[arm] == "better"]
    filled = [r for r in mb if r["grid_wrote"]]
    wf = [r for r in filled if (r["components"][arm]["covered_wrong"] > 0)]
    return {
        "a_worse": len(worse) <= params["worse_max_share"] * len(judged),
        "b_better_merged": len(better_mb) >= params["better_min_share_merged"] * len(mb),
        "c_wrong_fill": len(wf) <= params["wrong_fill_max_share"] * len(filled),
    }


def scanned(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r.get("stratum", "scanned") == "scanned"]


def n_scanned_wrote(rows: list[dict]) -> int:
    """The (d) minimum's count: judged SCANNED merged-body tables the grid WROTE."""
    return sum(1 for r in scanned(rows) if r["judged"] and r["merged_body"] and r["grid_wrote"])


def all_terms(rows: list[dict], params: dict[str, float], arm: str = "grid") -> dict[str, bool]:
    """Terms (a) (b) (c) pooled + (d) SCANS: (a) (b) (c) on the scanned stratum alone (D-207 MAJOR-B)."""
    t = terms(rows, params, arm)
    t["d_scans"] = all(terms(scanned(rows), params, arm).values())
    return t


def reading(rows: list[dict], params: dict[str, float]) -> str:
    return "PASS" if all(all_terms(rows, params).values()) else "FAIL"


def one_per_document(rows: list[dict]) -> list[dict]:
    """REPORT-ONLY (D-207 MINOR-1): the first judged table (by table id) of each document."""
    seen: dict[str, dict] = {}
    for r in sorted((r for r in rows if r["judged"]), key=lambda r: r["table_id"]):
        seen.setdefault(str(r.get("document", r["table_id"])), r)
    return list(seen.values())


def decide(
    rows: list[dict],
    params: dict[str, float],
    *,
    safety_defects: int,
    capture_complete: bool,
    rerun_rows: list[dict] | None,
    unchecked_pages: int = 0,
) -> dict[str, Any]:
    """The whole rule. C4 VERDICT STABILITY: the R2 wave's PASS / FAIL reading must equal R1's. C3: the plants of BOTH
    waves pooled."""
    judged = [r for r in rows if r["judged"]]
    mb = [r for r in judged if r["merged_body"]]
    rated = [r for r in rows if r["rated"]]
    cj = len(rated) - len(judged)
    planted = [r for r in judged if "planted_detected" in r]
    planted += [r for r in (rerun_rows or []) if r["judged"] and "planted_detected" in r]
    n_det = sum(r["planted_detected"] for r in planted)
    t = all_terms(rows, params)
    st = terms(scanned(rows), params)
    n_sw = n_scanned_wrote(rows)
    core = "PASS" if all(t.values()) else "FAIL"
    rerun_core = reading(rerun_rows, params) if rerun_rows else None
    agree = rerun_agreement(rows, rerun_rows or [])
    checks = {
        "capture_complete": capture_complete,
        "capture_self_checked": unchecked_pages == 0,
        "all_tables_rated": len(rated) == len(rows),
        "floor_in": len(judged) >= params["floor_in_min"],
        "floor_merged": len(mb) >= params["floor_merged_min"],
        "cannot_judge_share": (cj / len(rated) if rated else 1.0) <= params["cannot_judge_max"],
        "c3_planted_detected": len(planted) >= params["plant_min_n"]
        and n_det / len(planted) >= params["plant_detect_min"],
        "c4_verdict_stability": rerun_core is not None and rerun_core == core,
        "d_scanned_min": n_sw >= params["scanned_merged_min"],
    }
    if safety_defects:
        outcome = "SAFETY DEFECT"
    elif not all(checks.values()):
        outcome = "NO READING"
    else:
        outcome = core
    filled = [r for r in mb if r["grid_wrote"]]
    align_t = terms(rows, params, "align")
    return {
        "outcome": outcome,
        "params": dict(params),
        "checks": checks,
        "terms": t,
        "align_passes_a_b": align_t["a_worse"] and align_t["b_better_merged"],
        "fail_on_c_only": t["a_worse"]
        and t["b_better_merged"]
        and not t["c_wrong_fill"]
        and st["a_worse"]
        and st["b_better_merged"],
        "fail_on_d": t["a_worse"]
        and t["b_better_merged"]
        and t["c_wrong_fill"]
        and not t["d_scans"],
        "scanned_terms": st,
        "n_scanned_wrote": n_sw,
        "scan_counts": _scan_counts(rows),
        "n_in": len(rows),
        "n_judged": len(judged),
        "n_merged_judged": len(mb),
        "n_worse": sum(1 for r in judged if r["grid"] == "worse"),
        "n_better_merged": sum(1 for r in mb if r["grid"] == "better"),
        "wrong_fill_tables": [sum(1 for r in filled if r["wrong_fill"]), len(filled)],
        "wrong_fill_rows": [
            sum(r["components"]["grid"]["covered_wrong"] for r in filled),
            sum(r["filled_rows"] for r in filled),
        ],
        "planted": [n_det, len(planted)],
        "rerun": list(agree) if rerun_rows else None,
        "rerun_reading": rerun_core,
    }


def _scan_counts(rows: list[dict]) -> dict[str, int]:
    sj = [r for r in scanned(rows) if r["judged"]]
    mb = [r for r in sj if r["merged_body"]]
    wrote = [r for r in mb if r["grid_wrote"]]
    return {
        "pages": _pages(sj),
        "pages_scanned": _pages([r for r in sj if r.get("scan_kind", "scanned") == "scanned"]),
        "pages_simulated": _pages([r for r in sj if r.get("scan_kind") == "simulated"]),
        "rendered_pages": _pages(
            [r for r in rows if r["judged"] and r.get("stratum") == "rendered"]
        ),
        "judged": len(sj),
        "worse": sum(1 for r in sj if r["grid"] == "worse"),
        "merged": len(mb),
        "better_merged": sum(1 for r in mb if r["grid"] == "better"),
        "wrote": len(wrote),
        "wrong_fill": sum(1 for r in wrote if r["wrong_fill"]),
    }


def rerun_agreement(rows: list[dict], rerun_rows: list[dict]) -> tuple[int, int]:
    """REPORT-ONLY: of the tables judged in both waves (all pairs), how many read the SAME grid-vs-legacy verdict."""
    r2 = {r["table_id"]: r for r in rerun_rows if r["judged"]}
    pairs = [(r, r2[r["table_id"]]) for r in rows if r["judged"] and r["table_id"] in r2]
    return sum(1 for a, b in pairs if a["grid"] == b["grid"]), len(pairs)


def report_lines(rows: list[dict], d: dict[str, Any]) -> list[str]:
    """The card's figures (each with its fallback rate) and the report-only lines. Deterministic."""
    judged = [r for r in rows if r["judged"]]
    mb = [r for r in judged if r["merged_body"]]
    lines = [f"L17 OUTCOME {d['outcome']}", "CHECKS " + json.dumps(d["checks"], sort_keys=True)]
    lines.append("TERMS " + json.dumps(d["terms"], sort_keys=True))
    lines.append("(d) SCANNED-STRATUM TERMS " + json.dumps(d["scanned_terms"], sort_keys=True))
    lines += d_lines(d)
    lines += scan_kind_lines(rows)
    if d["outcome"] == "FAIL" and d["fail_on_c_only"] and d["align_passes_a_b"]:
        lines.append(
            "ALIGN-ONLY: FAIL on (c) WRONG FILL alone and the align arm passes (a) and (b)"
        )
    lines.append(figure("IN tables (key)", len(rows), len(rows), _fb(rows)))
    lines.append(figure("judged IN tables", len(judged), len(rows), _fb(rows)))
    lines.append(figure("judged MERGED-BODY tables", len(mb), len(judged), _fb(judged)))
    for arm in ("grid", "align"):
        for v in ("better", "same", "worse"):
            k = [r for r in judged if r[arm] == v]
            lines.append(
                figure(f"{arm} {v} than legacy (judged IN)", len(k), len(judged), _fb(judged))
            )
            km = [r for r in mb if r[arm] == v]
            lines.append(figure(f"{arm} {v} than legacy (MERGED-BODY)", len(km), len(mb), _fb(mb)))
    wt, wr = d["wrong_fill_tables"], d["wrong_fill_rows"]
    lines.append(figure("(c) grid merged-body tables with a WRONG FILL", wt[0], wt[1], Counter()))
    lines.append(f"(c) wrong fills {wr[0]} of {wr[1]} filled rows")
    for arm in ("legacy", "align", "grid"):
        tot = {k: sum(r["components"][arm][k] for r in judged) for k in COMPONENTS}
        lines.append(f"components {arm}: " + ", ".join(f"{arm} {k} {v}" for k, v in tot.items()))
    causes = Counter(r["cause"] for r in judged if r.get("cause"))
    for c in CAUSES:
        lines.append(f"REPORT-ONLY grid worse, cause {c}: {causes.get(c, 0)}")
    lines.append(
        figure(
            "C3 planted labels read not right (R1 + R2 pooled)",
            d["planted"][0],
            d["planted"][1],
            Counter(),
        )
    )
    if d["rerun"]:
        lines.append(f"C4 verdict stability: R2 reads {d['rerun_reading']}")
        lines.append(
            figure(
                "REPORT-ONLY C4 tables with the same grid verdict (all pairs)",
                d["rerun"][0],
                d["rerun"][1],
                Counter(),
            )
        )
    for st in ("scanned", "rendered"):  # R-142-173 (3): the rendered stratum reported apart
        sj = [r for r in judged if r["stratum"] == st]
        docs = Counter(str(r.get("document", r["table_id"])) for r in sj)
        top = max(docs.values(), default=0)
        lines.append(
            f"STRATUM {st} documents {len(docs)}, largest document {top} of {len(sj)} "
            f"({top / len(sj) if sj else 0.0:.2f})"
        )
        opd = one_per_document(sj)
        lines.append(
            f"REPORT-ONLY STRATUM {st} one table per document ({len(opd)} tables): terms "
            + json.dumps(terms(opd, params_of(d)), sort_keys=True)
        )
        for lang in sorted({r["language"] for r in sj}):
            lr = [r for r in sj if r["language"] == lang]
            lv = Counter(r["grid"] for r in lr)
            lines.append(
                f"REPORT-ONLY STRATUM {st} language {lang}: judged {len(lr)}, merged-body "
                f"{sum(1 for r in lr if r['merged_body'])}, grid better {lv.get('better', 0)} / same "
                f"{lv.get('same', 0)} / worse {lv.get('worse', 0)}"
            )
        smb = [r for r in sj if r["merged_body"]]
        vc = Counter(r["grid"] for r in sj)
        swf = sum(1 for r in smb if r["grid_wrote"] and r["wrong_fill"])
        lines.append(
            f"STRATUM {st}: judged {len(sj)}, merged-body {len(smb)}, grid better {vc.get('better', 0)} / same "
            f"{vc.get('same', 0)} / worse {vc.get('worse', 0)}, wrong-fill tables {swf}  [fallback "
            f"{sum(_fb(sj).values())} of {len(sj)}]"
        )
    lines.append("REPORT-ONLY per language (R-142-167; never a verdict term):")
    for lang in sorted({r["language"] for r in rows}):
        lr = [r for r in judged if r["language"] == lang]
        vc = Counter(r["grid"] for r in lr)
        lines.append(
            f"  {lang}: IN {sum(1 for r in rows if r['language'] == lang)}, judged {len(lr)}, grid better "
            f"{vc.get('better', 0)} / same {vc.get('same', 0)} / worse {vc.get('worse', 0)}"
        )
    return lines


def params_of(d: dict[str, Any]) -> dict[str, float]:
    return d["params"]


TERM_NAMES = {
    "a_worse": "(a) worse",
    "b_better_merged": "(b) better",
    "c_wrong_fill": "(c) wrong fill",
}


def scan_kind_of(manifest_rows: dict[str, dict[str, Any]], sha: str) -> str:
    """D-225 m4: a scanned-stratum document is a corpus-made SIMULATED scan when its manifest row names ``scan_of``."""
    return "simulated" if (manifest_rows.get(sha) or {}).get("scan_of") else "scanned"


def _pages(rows: list[dict]) -> int:
    return len(
        {
            (r.get("document"), r.get("page"), r["table_id"] if r.get("page") is None else "")
            for r in rows
        }
    )


def d_lines(d: dict[str, Any]) -> list[str]:
    """The (d) SCANS verdict lines, the reviewer's text verbatim (D-225 m1): PASS / FAIL on (d) / NO READING on the
    (d) minimum."""
    n, need = d["n_scanned_wrote"], int(d["params"]["scanned_merged_min"])
    if d["outcome"] == "NO READING" and not d["checks"]["d_scanned_min"]:
        return [
            f"NO READING: only {n} merged-row tables on scan pages were read (minimum {need}). Rendered pages cannot "
            "speak for scans. Option: more scan pages."
        ]
    if d["outcome"] == "FAIL" and d["fail_on_d"]:
        failed = ", ".join(TERM_NAMES[k] for k, v in sorted(d["scanned_terms"].items()) if not v)
        return [f"FAIL: the pooled reading passes; the scan pages alone do not ({failed})."]
    if d["outcome"] == "PASS":
        c = d["scan_counts"]
        return [
            f"PASS on {d['n_judged']} tables: {c['pages']} scan pages ({c['pages_scanned']} scanned documents + "
            f"{c['pages_simulated']} simulated scans) and {c['rendered_pages']} clean renders of born-digital tables, "
            f"all read by the same reader. On the scan pages alone: worse {c['worse']} of {c['judged']}, better "
            f"{c['better_merged']} of {c['merged']}, wrong fill {c['wrong_fill']} of {c['wrote']}. The rendered pages "
            "are not scans."
        ]
    return []


def scan_kind_lines(rows: list[dict]) -> list[str]:
    """REPORT-ONLY (D-225 m4): the scanned stratum's real scanned documents and corpus-made simulated scans apart."""
    out = []
    sj = [r for r in scanned(rows) if r["judged"]]
    for kind, label in (("scanned", "scanned documents"), ("simulated", "simulated scans")):
        kr = [r for r in sj if r.get("scan_kind", "scanned") == kind]
        vc = Counter(r["grid"] for r in kr)
        wrote = [r for r in kr if r["merged_body"] and r["grid_wrote"]]
        out.append(
            f"REPORT-ONLY (d) {label}: pages {_pages(kr)}, judged {len(kr)}, merged-body "
            f"{sum(1 for r in kr if r['merged_body'])}, grid better {vc.get('better', 0)} / same {vc.get('same', 0)} "
            f"/ worse {vc.get('worse', 0)}, wrong fill {sum(1 for r in wrote if r['wrong_fill'])} of {len(wrote)}"
        )
    return out


def guard_report(tables: list[dict]) -> list[str]:
    """REPORT-ONLY (r2 MINOR-B / MINOR-C): the guard's outcome keys, the clip's cost, the row-spanned cell lengths per
    script with the fill-bound hits — the evidence the provisional bounds are re-set from."""
    keys = Counter(k for t in tables for k in t["keys"]["grid"])
    prof: Counter[tuple[str, str]] = Counter()
    for t in tables:
        for n, script in t["spanned_profile"]:
            prof[(script, "<=64" if n <= 64 else ">64")] += 1
    out = ["REPORT-ONLY guard outcome keys (grid arm): " + json.dumps(dict(sorted(keys.items())))]
    out.append(
        f"REPORT-ONLY MINOR-B legacy_rect_if_unclipped {keys.get('legacy_rect_if_unclipped', 0)}, "
        f"legacy_span_clipped {keys.get('legacy_span_clipped', 0)}"
    )
    out.append(
        "REPORT-ONLY MINOR-C row-spanned cells by script and length: "
        + ", ".join(f"{s} {b}: {c}" for (s, b), c in sorted(prof.items()))
        + f"; fill_bound_hits {keys.get('fill_bound_hits', 0)}"
    )
    return out


def score(
    tables: list[dict],
    answers_r1: dict[str, dict],
    answers_r2: dict[str, dict] | None,
    params: dict[str, float],
    *,
    safety_defects: int,
    capture_complete: bool,
    unchecked_pages: int = 0,
) -> tuple[dict[str, Any], str]:
    rows = per_table(tables, answers_r1)
    rerun = (
        per_table([t for t in tables if t["table_id"] in answers_r2], answers_r2)
        if answers_r2
        else None
    )
    d = decide(
        rows,
        params,
        safety_defects=safety_defects,
        capture_complete=capture_complete,
        rerun_rows=rerun,
        unchecked_pages=unchecked_pages,
    )
    text = "\n".join(report_lines(rows, d) + guard_report(tables)) + "\n"
    return d, text


#: D-207 MINOR-5: the widening rule, as the card states it and the preflight prints it.
WIDENING_RULE = (
    "the widening stops when the KEY counts reach the stop (IN, merged-body, scanned merged-body) AND the preflight "
    "reads >= 0.95; below the stop, the controller either captures the widening in its order or declares NO READING; "
    "the choice is made on key counts only; the list exhausted below the stop -> NO READING, declared before any rater "
    "dispatch"
)


def scanned_stop(params: dict[str, float]) -> int:
    """The (d) minimum with room for cannot_judge, as :func:`widening_stop`: ceil(scanned_merged_min / (1 - cj))."""
    return math.ceil(params["scanned_merged_min"] / (1 - params["cannot_judge_max"]) - 1e-9)


def widening_stop(params: dict[str, float]) -> tuple[int, int]:
    """MINOR-8: the widening stops on KEY counts with room for cannot_judge: ceil(floor / (1 - cannot_judge_max))."""
    room = 1 - params["cannot_judge_max"]
    return math.ceil(params["floor_in_min"] / room - 1e-9), math.ceil(
        params["floor_merged_min"] / room - 1e-9
    )


# ------------------------------------------------------------------------------------------------- C4 / EVAL.09


def simulate(
    params: dict[str, float],
    *,
    p_better: float,
    p_worse: float,
    n_in: int,
    n_merged: int,
    true_wrong_fill: float = 0.0,
    trials: int = 10000,
    seed: int = 4331117,
    p_rater_flip: float = 0.0,
    p_false_wrong: float = 0.0,
    p_miss_wrong: float = 0.0,
    p_miss_plant: float | None = None,
    fallback_merged: float = 0.0,
    n_scanned_in: int | None = None,
    n_scanned_merged: int | None = None,
    scanned_p_better: float | None = None,
    scanned_p_worse: float | None = None,
    scanned_true_wrong_fill: float | None = None,
    fallback_scanned: float | None = None,
) -> dict[str, float]:
    """P(each outcome) of the WHOLE rule through :func:`decide` (r3, the review's MAJOR-1 / MAJOR-2 model):
    - every table's true grid verdict is better w.p. ``p_better``, worse w.p. ``p_worse``, same otherwise; each wave's
      rater flips a table's verdict to a random other one w.p. ``p_rater_flip`` (R1 and R2 independent; R2 is FULL);
    - (c): a merged-body table the grid wrote carries a TRUE wrong fill w.p. ``true_wrong_fill``; the rater reads a
      true one as wrong w.p. 1 - ``p_miss_wrong`` (the one-sided risk: a miss pushes toward PASS) and a clean one as
      wrong w.p. ``p_false_wrong``;
    - C3: a plant on EVERY merged-body table the grid wrote (``fallback_merged`` of them fell back), in R1 and in R2,
      pooled; a plant is missed w.p. ``p_miss_plant`` (default ``p_rater_flip``).
    - STRATA (D-207 MAJOR-B, term (d)): the first ``n_scanned_merged`` merged-body tables and the first
      ``n_scanned_in - n_scanned_merged`` other tables are SCANNED, the rest RENDERED (default: every table scanned);
      the scanned tables draw from ``scanned_p_better`` / ``scanned_p_worse`` / ``scanned_true_wrong_fill`` /
      ``fallback_scanned`` when given (a SCAN-ONLY HARM: the rendered tables keep the pooled rates).
    Floors and capture are met (n is the floor); NO READING counts as a different verdict. ``FAIL_D_ONLY``: the share
    of trials that read FAIL with the pooled terms passing and (d) failing. Deterministic (seeded)."""
    rng = random.Random(seed)
    c: Counter[str] = Counter()
    miss_plant = p_rater_flip if p_miss_plant is None else p_miss_plant
    sm = n_merged if n_scanned_merged is None else n_scanned_merged
    si = n_in - (n_merged - sm) if n_scanned_in is None else n_scanned_in
    s_other = si - sm

    def is_scanned(i: int) -> bool:
        return i < sm if i < n_merged else i - n_merged < s_other

    def rate(i: int, pooled: float, scan: float | None) -> float:
        return scan if scan is not None and is_scanned(i) else pooled

    def observe(v: str) -> str:
        if p_rater_flip and rng.random() < p_rater_flip:
            return rng.choice([x for x in ("better", "same", "worse") if x != v])
        return v

    for _ in range(trials):
        truth = []
        for i in range(n_in):
            u = rng.random()
            pb, pw = rate(i, p_better, scanned_p_better), rate(i, p_worse, scanned_p_worse)
            v = "better" if u < pb else "worse" if u < pb + pw else "same"
            wrote = i < n_merged and rng.random() >= rate(i, fallback_merged, fallback_scanned)
            twf = wrote and rng.random() < rate(i, true_wrong_fill, scanned_true_wrong_fill)
            truth.append((v if wrote or i >= n_merged else "same", wrote, twf))

        def wave(truth: list[tuple[str, bool, bool]] = truth) -> list[dict]:
            rows = []
            for i, (v, wrote, twf) in enumerate(truth):
                wf = (
                    (rng.random() >= p_miss_wrong)
                    if twf
                    else (wrote and rng.random() < p_false_wrong)
                )
                g = observe(v)
                comp = {k: 0 for k in COMPONENTS}
                comp["covered_wrong"] = int(wf)
                r: dict[str, Any] = {
                    "table_id": f"t{i}",
                    "judged": True,
                    "rated": True,
                    "merged_body": i < n_merged,
                    "grid_wrote": wrote,
                    "filled_rows": 2 if wrote else 0,
                    "grid": g,
                    "align": g,
                    "wrong_fill": wf,
                    "stratum": "scanned" if is_scanned(i) else "rendered",
                    "components": {"grid": comp, "align": {k: 0 for k in COMPONENTS}},
                }
                if wrote:
                    r["planted_detected"] = rng.random() >= miss_plant
                rows.append(r)
            return rows

        r1, r2 = wave(), wave()
        d = decide(r1, params, safety_defects=0, capture_complete=True, rerun_rows=r2)
        c[d["outcome"]] += 1
        if d["outcome"] == "FAIL" and d["fail_on_d"]:
            c["FAIL_D_ONLY"] += 1
    return {k: round(c[k] / trials, 4) for k in ("PASS", "FAIL", "NO READING", "FAIL_D_ONLY")}


#: The C4 cases [P:] (r3). KNOWN-BETTER: the emission-faithful grid (merged-body tables better, no worse table, no true
#: wrong fill; the card's preflight re-derives p_better from the replay's fallback share before any rating). KNOWN-WORSE
#: (1) rotated: wrong labels AND values in covered rows (better 0.20 / worse 0.30); (2) LABELS-ONLY: the grid realigns
#: the values (it reads better by errors) but every merged-body table carries a wrong fill — only term (c) catches it.
SIM_CASES = (
    ("known-better", 0.90, 0.00, 0.0),
    ("known-worse rotated", 0.20, 0.30, 0.0),
    ("known-worse labels-only", 0.85, 0.00, 1.0),
)
#: D-207: the scanned stratum's expected KEY counts (IN, merged-body) from the supply census, for the c4-sim rows.
EXPECTED_SCANNED = (42, 17)
#: The rater noise of the C4 lines: a verdict flipped w.p. 0.10 per wave, a clean merged-body table read with a wrong
#: fill w.p. 0.05, a true wrong fill missed w.p. 0.10, a plant missed w.p. 0.10.
NOISE = {"p_rater_flip": 0.10, "p_false_wrong": 0.05, "p_miss_wrong": 0.10}


def simulation_report(params: dict[str, float], trials: int = 10000) -> str:
    """The card's C4 / EVAL.09 simulation of the WHOLE rule at the floors and 1.5x, noise-free and with :data:`NOISE`;
    plus REPORT-ONLY sensitivity rows (the weaker known-better 0.80 / 0.03; the one-sided risk: half the wrong fills
    missed). Deterministic."""
    n0, m0 = int(params["floor_in_min"]), int(params["floor_merged_min"])
    out = [
        f"L17 C4 sim r6 (whole rule: terms a-d with strata, pooled plants, verdict stability); trials {trials}; params "
        + json.dumps(params, sort_keys=True)
    ]
    for n_in, n_merged in ((n0, m0), (n0 * 3 // 2, m0 * 3 // 2)):
        for noisy in (False, True):
            noise = NOISE if noisy else {}
            for name, pb, pw, twf in SIM_CASES:
                r = simulate(
                    params,
                    trials=trials,
                    p_better=pb,
                    p_worse=pw,
                    true_wrong_fill=twf,
                    n_in=n_in,
                    n_merged=n_merged,
                    **noise,
                )
                want = "FAIL" if name.startswith("known-worse") else "PASS"
                out.append(
                    f"sim {name} (better {pb:.2f}, worse {pw:.2f}, wrong-fill {twf:.2f}) n_in {n_in} n_merged "
                    f"{n_merged} noise {'on' if noisy else 'off'}: P(same verdict {want}) {r[want]:.4f} "
                    f"(P NO READING {r['NO READING']:.4f})"
                )
    for name, kw, want in (
        (
            "REPORT-ONLY weaker known-better (better 0.80, worse 0.03)",
            {"p_better": 0.80, "p_worse": 0.03},
            "PASS",
        ),
        (
            "REPORT-ONLY one-sided risk: labels-only, half the wrong fills missed",
            {"p_better": 0.85, "p_worse": 0.0, "true_wrong_fill": 1.0, "p_miss_wrong": 0.5},
            "FAIL",
        ),
        (
            "REPORT-ONLY a rater catching half the plants",
            {"p_better": 0.90, "p_worse": 0.0, "p_miss_plant": 0.5},
            "NO READING",
        ),
    ):
        args = {**NOISE, **kw}
        r = simulate(params, n_in=n0, n_merged=m0, trials=trials, **args)
        out.append(f"sim {name} n_in {n0} n_merged {m0}: P({want}) {r[want]:.4f}")
    # D-190 MAJOR-3 (4): the known-better from the FLOOR to the widening STOP, at 0 and 15% merged-body fallback —
    # the preflight model (emission-faithful rater: every written table better, fallbacks same) and the named case
    _, m_stop = widening_stop(params)
    for fb in (0.0, 0.15):
        for m in range(m0, m_stop + 1):
            n = m * n0 // m0
            pf = simulate(
                params,
                p_better=1.0,
                p_worse=0.0,
                n_in=n,
                n_merged=m,
                fallback_merged=fb,
                trials=trials,
                **NOISE,
            )
            nm = simulate(
                params,
                p_better=0.90,
                p_worse=0.0,
                n_in=n,
                n_merged=m,
                fallback_merged=fb,
                trials=trials,
                **NOISE,
            )
            out.append(
                f"range n_in {n} n_merged {m} fallback {fb:.2f}: known-better P(PASS) preflight model "
                f"{pf['PASS']:.4f}, named case (better 0.90) {nm['PASS']:.4f}"
            )
    # R-142-173 / D-201 (5) + D-207 MAJOR-B: the expected counts of option B WITH STRATA — the scanned population
    # (~42 IN / ~17 merged-body, the supply census) plus the RENDERED list (rendered-counts.json: 35 pages holding 41
    # source merged-body tables, rebuilt under the isolated converter) at an ASSUMED emission yield of 0.5 (~20
    # merged-body) or 0.35 (~14); every rendered IN table merged-body (the list holds only those)
    s_in, s_mb = EXPECTED_SCANNED
    for label, r_mb in (
        ("expected option B, pooled (scanned ~42/17 + rendered ~20/20 at yield 0.5)", 20),
        ("expected option B, pooled, rendered yield 0.35 (~14/14)", 14),
    ):
        for fb in (0.0, 0.15):
            r = simulate(
                params,
                p_better=1.0,
                p_worse=0.0,
                n_in=s_in + r_mb,
                n_merged=s_mb + r_mb,
                n_scanned_in=s_in,
                n_scanned_merged=s_mb,
                fallback_merged=fb,
                trials=trials,
                **NOISE,
            )
            out.append(
                f"{label} n_in {s_in + r_mb} n_merged {s_mb + r_mb} (scanned {s_in}/{s_mb}) fallback {fb:.2f}: "
                f"known-better P(PASS) {r['PASS']:.4f} (P NO READING {r['NO READING']:.4f})"
            )
    for fb in (0.0, 0.15):
        r = simulate(
            params,
            p_better=1.0,
            p_worse=0.0,
            n_in=s_in,
            n_merged=s_mb,
            fallback_merged=fb,
            trials=trials,
            **NOISE,
        )
        out.append(
            f"expected scanned stratum alone (~{s_in}/{s_mb}: under the merged-body floor) n_in {s_in} n_merged {s_mb} "
            f"fallback {fb:.2f}: known-better P(PASS) {r['PASS']:.4f}"
        )
    # D-207 MAJOR-B: term (d) across the count range — scanned merged-body tables from the (d) minimum up (scanned IN in
    # the census's ratio 42/17), the rendered stratum fixed at ~20/20; known-better (every written table better) and
    # the SCAN-ONLY HARM known-bad (rendered tables better, scanned tables no better: the gain does not carry to scans)
    need = int(params["scanned_merged_min"])
    for fb in (0.0, 0.15):
        for m in range(need, need + 13):
            si = round(m * s_in / s_mb)
            kw = {
                "n_in": si + 20,
                "n_merged": m + 20,
                "n_scanned_in": si,
                "n_scanned_merged": m,
                "fallback_merged": fb,
                "trials": trials,
                **NOISE,
            }
            kb = simulate(params, p_better=1.0, p_worse=0.0, **kw)
            harm = simulate(params, p_better=1.0, p_worse=0.0, scanned_p_better=0.0, **kw)
            out.append(
                f"(d) range scanned merged-body {m} scanned IN {si} + rendered 20/20 fallback {fb:.2f}: known-better "
                f"P(PASS) {kb['PASS']:.4f} (P NO READING {kb['NO READING']:.4f}); scan-only harm P(FAIL) "
                f"{harm['FAIL']:.4f}, of which FAIL on (d) alone {harm['FAIL_D_ONLY']:.4f}"
            )
    out.append(
        "ledger independence: the simulation draws every table independently; the real tables cluster by document "
        "(the rendered list caps 3 pages per document; the replay prints each stratum's documents and its largest "
        "document's share) — the one-table-per-document terms are printed REPORT-ONLY beside the verdict"
    )
    # (5) the price of 0.20; M-a the false-wrong assumption; M-b the one-sided risk — all REPORT-ONLY ledger rows
    p15 = {**params, "wrong_fill_max_share": 0.15}
    for share in (0.30, 0.40):
        kw = {"p_better": 0.85, "p_worse": 0.0, "true_wrong_fill": share}
        a = simulate(params, n_in=n0, n_merged=m0, trials=trials, **NOISE, **kw)
        b = simulate(p15, n_in=n0, n_merged=m0, trials=trials, **NOISE, **kw)
        out.append(
            f"ledger price of {params['wrong_fill_max_share']:.2f}: true wrong-fill share {share:.2f} reads FAIL "
            f"{a['FAIL']:.4f} ({b['FAIL']:.4f} at 0.15)"
        )
    for fw in (0.08, 0.10):
        r = simulate(
            params,
            p_better=0.90,
            p_worse=0.0,
            n_in=n0,
            n_merged=m0,
            trials=trials,
            **{**NOISE, "p_false_wrong": fw},
        )
        out.append(
            f"ledger false wrong fill {fw:.2f} (assumed 0.05): known-better P(PASS) {r['PASS']:.4f}"
        )
    for share in (0.40, 0.25):
        r = simulate(
            params,
            p_better=0.85,
            p_worse=0.0,
            true_wrong_fill=share,
            n_in=n0,
            n_merged=m0,
            trials=trials,
            **{**NOISE, "p_miss_wrong": 0.5},
        )
        out.append(
            f"ledger one-sided risk: half the wrong fills missed, true wrong-fill share {share:.2f}: "
            f"P(PASS) {r['PASS']:.4f}"
        )
    return "\n".join(out) + "\n"


def capture_check(counts: dict[str, Any], params: dict[str, float]) -> dict[str, Any]:
    """R-142-173 (4): read BEFORE rating. The rendered stratum's emission share (source merged-body tables dots emitted as
    merged-body) beside the replay's KEY counts; when the key counts cannot reach the floors (merged-body or IN below
    the floor) the reading is NO READING, declared before any rater dispatch (the widening is optional: ~1 merged-body
    per 135 calls)."""
    em = counts.get("rendered_emission") or {}
    mb, n_in = int(counts.get("merged_body_tables", 0)), int(counts.get("in_tables", 0))
    strata = counts.get("strata") or {}
    smb = int((strata.get("scanned") or {}).get("merged_body_tables", mb if not strata else 0))
    short = (
        mb < params["floor_merged_min"]
        or n_in < params["floor_in_min"]
        or smb < params["scanned_merged_min"]
    )
    why = (
        f"rendered emission share {em.get('share')} ({em.get('emitted_merged_body')} of {em.get('source_merged_body')} "
        f"source merged-body tables); key counts IN {n_in} / merged-body {mb} / scanned merged-body {smb} vs floors "
        f"{int(params['floor_in_min'])} / {int(params['floor_merged_min'])} / (d) minimum "
        f"{int(params['scanned_merged_min'])}"
    )
    return {
        "action": "NO READING (declared before any rater dispatch)" if short else "rate",
        "why": why,
        "share": em.get("share"),
        "key_in": n_in,
        "key_merged": mb,
        "key_scanned_merged": smb,
    }


def widening_decision(
    tables: list[dict], params: dict[str, float], *, list_exhausted: bool, trials: int = 10000
) -> dict[str, Any]:
    """D-190 MAJOR-3: the widening continues until the KEY counts reach the stop (:func:`widening_stop`) AND the
    preflight reads >= 0.95, or the list is exhausted. List exhausted with a key floor or the preflight unmet -> NO
    READING, declared before any rater dispatch (owner option: the lever stays OFF for the Wave 10 re-ingest and L17
    re-runs on the Wave 10 store)."""
    n_stop, m_stop = widening_stop(params)
    s_stop = scanned_stop(params)
    n_in = len(tables)
    n_mb = sum(1 for t in tables if t["merged_body"])
    pf = preflight(tables, params, trials=trials)
    s_ok = pf["n_scanned_written"] >= s_stop  # the (d) minimum counts the tables the grid WROTE
    key_ok = n_in >= n_stop and n_mb >= m_stop and s_ok
    if key_ok and pf["p_pass"] >= 0.95:
        action = "stop"
    elif not list_exhausted:
        action = "widen"
    else:
        action = "NO READING (declared before any rater dispatch)"
    return {
        "action": action,
        "key_in": n_in,
        "key_merged": n_mb,
        "key_scanned_merged": pf["n_scanned_written"],
        "key_stop": [n_stop, m_stop, s_stop],
        "key_stop_met": key_ok,
        "scanned_stop_met": s_ok,
        "preflight": pf,
        "rule": WIDENING_RULE,
    }


def decision_line(cc: dict[str, Any], w: dict[str, Any]) -> str:
    """D-207 MINOR-5: the ONE preflight decision line the controller acts on."""
    stop = w["key_stop"]
    keys = (
        f"key IN {w['key_in']} / merged-body {w['key_merged']} / scanned merged-body {w['key_scanned_merged']} vs "
        f"stop {stop[0]} / {stop[1]} / {stop[2]}; preflight P(PASS) {w['preflight']['p_pass']:.4f}"
    )
    if w["action"] == "stop" and cc["action"] == "rate":
        return f"PREFLIGHT DECISION rate ({keys})"
    if w["action"] == "widen":
        return (
            "PREFLIGHT DECISION below the stop: capture the widening in its order, or declare NO READING (the "
            f"controller's choice, made on key counts only) ({keys})"
        )
    return (
        f"PREFLIGHT DECISION NO READING, declared before any rater dispatch ({keys}; {cc['why']})"
    )


def preflight(
    tables: list[dict], params: dict[str, float], *, trials: int = 10000
) -> dict[str, Any]:
    """MINOR-4: the C4 known-better DEFINED FROM THE REPLAY, before any rating — an emission-faithful rater: merged-body
    tables better w.p. 1 - their fallback share, no worse table, no wrong fill; the whole rule simulated at the
    replay's KEY counts with :data:`NOISE`. P(PASS) < 0.95 -> widen first."""
    mb = [t for t in tables if t["merged_body"]]
    fb = sum(1 for t in mb if fallback_reason(t["keys"]["grid"]) is not None)
    p_mb = round(1 - fb / len(mb), 4) if mb else 0.0
    sc = [t for t in tables if t.get("stratum", "scanned") == "scanned"]
    smb = [t for t in sc if t["merged_body"]]
    sfb = sum(1 for t in smb if fallback_reason(t["keys"]["grid"]) is not None)
    r = simulate(
        params,
        p_better=1.0,
        p_worse=0.0,
        n_in=len(tables),
        n_merged=len(mb),
        trials=trials,
        fallback_merged=fb / len(mb) if mb else 0.0,
        n_scanned_in=len(sc),
        n_scanned_merged=len(smb),
        fallback_scanned=sfb / len(smb) if smb else 0.0,
        **NOISE,
    )
    return {
        "n_in": len(tables),
        "n_merged": len(mb),
        "n_scanned_merged": len(smb),
        "n_scanned_written": len(smb) - sfb,
        "p_better_merged": p_mb,
        "p_pass": r["PASS"],
        "action": "rate" if r["PASS"] >= 0.95 else "widen first",
    }


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in jsonl_lines(path.read_text(encoding="utf-8")) if x.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="stage", required=True)
    s = sub.add_parser("score")
    s.add_argument("--run-root", required=True, type=Path)
    s.add_argument("--private", required=True, type=Path)
    s.add_argument("--params", required=True, type=Path)
    s.add_argument("--manifest", type=Path, default=None)
    s.add_argument("--out", type=Path, default=None)
    m = sub.add_parser("simulate")
    m.add_argument("--params", required=True, type=Path)
    m.add_argument("--out", required=True, type=Path)
    pf = sub.add_parser("preflight")
    pf.add_argument("--run-root", required=True, type=Path)
    pf.add_argument("--params", required=True, type=Path)
    pf.add_argument(
        "--list-exhausted", action="store_true", help="the widening list has no block left"
    )
    a = ap.parse_args(argv)
    params = load_params(a.params)
    if a.stage == "preflight":
        cc = capture_check(
            json.loads((a.run_root / "replay-counts.json").read_text(encoding="utf-8")), params
        )
        print("CAPTURE-CHECK " + json.dumps(cc, sort_keys=True))
        res = widening_decision(
            _jsonl(a.run_root / "local-only" / "replay" / "tables.jsonl"),
            params,
            list_exhausted=a.list_exhausted,
        )
        print("WIDENING " + json.dumps(res, sort_keys=True))
        print(decision_line(cc, res))
        if res["action"] == "stop" and cc["action"] != "rate":
            return 2
        return {"stop": 0, "widen": 1}.get(res["action"], 2)
    if a.stage == "simulate":
        a.out.write_text(simulation_report(params), encoding="utf-8")
        print(a.out.read_text(encoding="utf-8"), end="")
        return 0
    from oi433_l17.prescreen import language_of, load_manifest

    tables = _jsonl(a.run_root / "local-only" / "replay" / "tables.jsonl")
    mrows = load_manifest(a.manifest) if a.manifest and a.manifest.is_file() else {}
    for t in tables:  # a rendered page's language is the census's (its file is not a manifest row)
        t["language"] = t.get("rendered_lang") or language_of(mrows, t["sha256"])
        t["scan_kind"] = scan_kind_of(mrows, t["sha256"])  # D-225 m4: report-only, never a term
    counts = json.loads((a.run_root / "replay-counts.json").read_text(encoding="utf-8"))
    complete = bool(counts.get("capture_complete"))
    for w in ("R1", "R2"):
        if (a.private / f"answers-{w}.jsonl").is_file() and not (
            a.private / f"audit-{w}.json"
        ).is_file():
            raise SystemExit(f"REFUSE: answers for {w} without its audit record")
    r1f, r2f = a.private / "answers-R1.jsonl", a.private / "answers-R2.jsonl"
    if not r1f.is_file():
        raise SystemExit("REFUSE: no collected R1 answers (instrument.py collect --wave R1)")
    ans1 = {r["table_id"]: r for r in _jsonl(r1f)}
    ans2 = {r["table_id"]: r for r in _jsonl(r2f)} if r2f.is_file() else None
    d, text = score(
        tables,
        ans1,
        ans2,
        params,
        safety_defects=int(counts.get("safety_defects", 0)),
        capture_complete=complete,
        unchecked_pages=int(counts.get("self_check_unchecked", 1)),
    )
    if a.out:
        a.out.write_text(text, encoding="utf-8")
    print(text, end="")
    return {"PASS": 0, "FAIL": 0, "NO READING": 0}.get(d["outcome"], 3)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
