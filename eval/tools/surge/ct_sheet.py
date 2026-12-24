"""The GRADED demonstration sheet of lane L-CT (session 115; PLAN ROW 4 + FOLD MAP r1 MINOR 1/3/4 + r2 MINOR 2) —
composer <facts> rows (claim_table_mode = "rows") vs lever OFF on the frozen surge pack, chain5 (one serve).

REPORT-ONLY (D-IMPL-278 decision 1; surge is report-only by owner ruling): no PASS/FAIL, no bar, no gate row. The one
pre-registered DESCRIPTIVE statement (PLAN G1, pinned before any grade file was read) is written per priority class:

  "rows beat their target cases in class P" ONLY when, in P, on BOTH accuracy (a) and completeness (c):
     net(ROWS-OFF) > 0 AND the exact two-sided sign test over ROWS-vs-OFF discordant pairs has p < 0.05,
     net(ROWS-OFF) > net(OFF2-OFF), and the OFF2-vs-OFF noise arm has p >= 0.05;
  AND net(ROWS-KWR) > 0 on (a).
  If OFF2-OFF has p < 0.05 on either metric: "instrument drift — no reading". Otherwise "not demonstrated on this pack
  in P"; when |net(ROWS-OFF)| <= the noise arm's discordant volume on a metric it adds "not distinguishable from noise".
  A P1 shortfall is never offset by P2/P3 (LANE-RULES 26).

NON-COMPARABILITY (Fable r2 MINOR 2): these grades were read against the blocks the ANSWER cites (ct_shards). Every
earlier graded surge reading (sessions 84 / 112 / 114) was graded against every OFFERED block (grade_prep's cited view),
more leniently than the pinned rubric states; no hallucination / accuracy / completeness figure from this lane may be
compared with them.

CLI::

    python -m surge.ct_sheet --chain <chain5> --folds <fold root> --items-t <T items> --items-n <N100 items>
        --items-u <U100 items> [--kw-scan <p38 json>] --out <sheet.json>
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any

NON_COMPARABILITY = (
    "L-CT's grader readings are graded against the blocks the ANSWER cites (ct_shards). Every earlier graded surge "
    "reading (sessions 84 / 112 / 114) was graded against every OFFERED block (grade_prep's cited view), more leniently "
    "than the pinned rubric states; no hallucination / accuracy / completeness figure from this lane may be compared "
    "with them."
)
FIRST_CLASS = {"ru", "zh", "es"}
METRICS = ("accuracy", "completeness")
ALPHA = 0.05


def pair_class(q: str, ev: str) -> str:
    if q == "en":
        return "P1" if ev == "en" or ev in FIRST_CLASS else "P2"
    return "P3" if ev == "en" else "P2"


def item_class(item: dict) -> str:
    """Highest-priority class among the item's (question, evidence-language) pairs; unanswerable = "U"."""
    if not item.get("answerable"):
        return "U"
    return min(pair_class(item["language"], e["doc_language"]) for e in item["evidence"])


def sign_test_p(n_plus: int, n_minus: int) -> float | None:
    """Exact two-sided binomial sign test over discordant pairs (p = 0.5); None when there are none."""
    n = n_plus + n_minus
    if n == 0:
        return None
    k = min(n_plus, n_minus)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, 2 * tail)


def paired(a: dict[str, dict], b: dict[str, dict], metric: str, ids: list[str]) -> dict[str, Any]:
    """b vs a on ``metric`` over ``ids`` graded in both: better = b > a."""
    plus = minus = equal = 0
    for i in ids:
        x, y = (a.get(i) or {}).get(metric), (b.get(i) or {}).get(metric)
        if x is None or y is None:
            continue
        if y > x:
            plus += 1
        elif y < x:
            minus += 1
        else:
            equal += 1
    return {
        "n_plus": plus,
        "n_minus": minus,
        "equal": equal,
        "net": plus - minus,
        "p": sign_test_p(plus, minus),
    }


def g1_statement(cls: str, c: dict[str, dict[str, dict]]) -> dict[str, Any]:
    """``c[contrast][metric]`` with contrasts rows-off, off2-off, rows-kwr (see the module docstring)."""
    noise_sig = [
        m for m in METRICS if (c["off2-off"][m]["p"] is not None and c["off2-off"][m]["p"] < ALPHA)
    ]
    if noise_sig:
        return {
            "statement": f"instrument drift — no reading (class {cls}; OFF-2 vs OFF p < {ALPHA} on {noise_sig})"
        }
    ok = (
        all(
            c["rows-off"][m]["net"] > 0
            and c["rows-off"][m]["p"] is not None
            and c["rows-off"][m]["p"] < ALPHA
            and c["rows-off"][m]["net"] > c["off2-off"][m]["net"]
            for m in METRICS
        )
        and c["rows-kwr"]["accuracy"]["net"] > 0
    )
    if ok:
        return {"statement": f"rows beat their target cases in class {cls}"}
    noise = [
        m
        for m in METRICS
        if abs(c["rows-off"][m]["net"]) <= c["off2-off"][m]["n_plus"] + c["off2-off"][m]["n_minus"]
    ]
    s = f"not demonstrated on this pack in class {cls}"
    if noise:
        s += f"; not distinguishable from noise on {noise}"
    return {"statement": s}


def _jl(p: Path) -> list[dict]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def load_grades(fold_root: Path, arm: str) -> dict[str, dict]:
    return {
        r["unit_id"]: r
        for r in _jl(fold_root / arm / "grades.jsonl")
        if "unit_id" in r and not r.get("canary")
    }  # skips the grades.jsonl header row


def harm(g: dict) -> bool:
    return g.get("hallucination") not in (None, "none")


def abst_failure(g: dict) -> bool:
    return g.get("abstention") in ("answered", "abstained_with_fabrication")


def cited_kinds(rec: dict) -> Counter:
    import re

    blocks = {str(c.get("cite_id")): c for c in rec.get("citations") or []}
    return Counter(
        blocks[m]["kind"]
        for m in set(re.findall(r"\[(\d+)\]", rec.get("markdown") or ""))
        if m in blocks
    )


def build(args: argparse.Namespace) -> dict[str, Any]:
    folds = Path(args.folds)
    chain = Path(args.chain)
    items = {
        "T": _jl(Path(args.items_t)),
        "N": _jl(Path(args.items_n)),
        "U": _jl(Path(args.items_u)),
    }
    g = {
        a: load_grades(folds, a)
        for a in ("T-off", "T-rows", "T-kwr", "T-off2", "N-off", "N-rows", "U-off", "U-rows")
    }
    sheet: dict[str, Any] = {
        "non_comparability": NON_COMPARABILITY,
        "report_only": True,
        "by_class": {},
    }
    fold_reports = {
        a: json.loads((folds / a / "fold-report.json").read_text()) for a in [*g, "canary"]
    }
    sheet["coverage"] = {
        a: {k: r.get(k) for k in ("items_sent", "graded", "refused", "coverage_identity_ok")}
        for a, r in fold_reports.items()
    }
    sheet["canary_agreement"] = {
        "per_criterion": fold_reports["canary"]["canary_agreement"]["per_criterion"],
        "n_canaries": fold_reports["canary"]["canary_agreement"]["n_canaries"],
        "caveat": "owner grades were set under the OLD view (every offered block); graders saw the cited blocks only",
    }
    raw_kwr = {
        r["unit_id"]: r for r in _jl(chain / "T-kwr" / "raw.jsonl") if r.get("kind") != "header"
    }
    raw_rows = {
        r["unit_id"]: r for r in _jl(chain / "T-rows" / "raw.jsonl") if r.get("kind") != "header"
    }
    kw_scan = json.loads(Path(args.kw_scan).read_text()) if args.kw_scan else None
    by_cls: dict[str, list[str]] = {}
    for it in items["T"]:
        by_cls.setdefault(item_class(it), []).append(it["id"])
    for cls in ("P1", "P2", "P3"):
        ids = by_cls.get(cls, [])
        c = {
            "rows-off": {m: paired(g["T-off"], g["T-rows"], m, ids) for m in METRICS},
            "off2-off": {m: paired(g["T-off"], g["T-off2"], m, ids) for m in METRICS},
            "kwr-off": {m: paired(g["T-off"], g["T-kwr"], m, ids) for m in METRICS},
            "rows-kwr": {m: paired(g["T-kwr"], g["T-rows"], m, ids) for m in METRICS},
        }
        ceiling = sum(
            1
            for i in ids
            if i in g["T-off"]
            and ((g["T-off"][i]["accuracy"] or 0) < 3 or (g["T-off"][i]["completeness"] or 0) < 3)
        )
        harm_t = {
            a: sum(harm(g[a][i]) for i in ids if i in g[a])
            for a in ("T-off", "T-rows", "T-kwr", "T-off2")
        }
        kwr_cites_row = [
            i for i in ids if i in raw_kwr and cited_kinds(raw_kwr[i]).get("claim_row")
        ]
        rows_cites_row = [
            i for i in ids if i in raw_rows and cited_kinds(raw_rows[i]).get("claim_row")
        ]
        kwsplit = {
            "items_kwr_answer_cites_a_row": len(kwr_cites_row),
            "rows_vs_kwr_on_those": {
                m: paired(g["T-kwr"], g["T-rows"], m, kwr_cites_row) for m in METRICS
            },
            "harm_kwr_vs_rows_on_those": {
                "T-rows": sum(harm(g["T-rows"][i]) for i in kwr_cites_row if i in g["T-rows"]),
                "T-kwr": sum(harm(g["T-kwr"][i]) for i in kwr_cites_row if i in g["T-kwr"]),
            },
        }
        if kw_scan is not None:
            carried = [
                i for i in ids if i in set(kw_scan.get("items_answer_carries_a_moved_value", []))
            ]
            kwsplit["items_kwr_answer_carries_a_moved_value"] = len(carried)
            kwsplit["rows_vs_kwr_on_carried"] = {
                m: paired(g["T-kwr"], g["T-rows"], m, carried) for m in METRICS
            }
            kwsplit["harm_on_carried"] = {
                "T-rows": sum(harm(g["T-rows"][i]) for i in carried if i in g["T-rows"]),
                "T-kwr": sum(harm(g["T-kwr"][i]) for i in carried if i in g["T-kwr"]),
            }
        sheet["by_class"][cls] = {
            "T_items": len(ids),
            "G1": {
                "contrasts": c,
                "ceiling_off_items_with_a_or_c_below_3": ceiling,
                **g1_statement(cls, c),
                "items_rows_answer_cites_a_row": len(rows_cites_row),
                "kwr_split": kwsplit,
            },
            "G2_T_hallucination_not_none": harm_t,
        }
    # G2 on N, by class
    n_cls: dict[str, list[str]] = {}
    for it in items["N"]:
        n_cls.setdefault(item_class(it), []).append(it["id"])
    for cls in ("P1", "P2", "P3"):
        ids = n_cls.get(cls, [])
        sheet["by_class"][cls]["G2_N"] = {
            "N_items": len(ids),
            "hallucination_not_none": {
                a: sum(harm(g[a][i]) for i in ids if i in g[a]) for a in ("N-off", "N-rows")
            },
            "paired": {m: paired(g["N-off"], g["N-rows"], m, ids) for m in METRICS},
            "harm_flips_off_to_rows": {
                "none_to_harm": sum(
                    1
                    for i in ids
                    if i in g["N-off"]
                    and i in g["N-rows"]
                    and not harm(g["N-off"][i])
                    and harm(g["N-rows"][i])
                ),
                "harm_to_none": sum(
                    1
                    for i in ids
                    if i in g["N-off"]
                    and i in g["N-rows"]
                    and harm(g["N-off"][i])
                    and not harm(g["N-rows"][i])
                ),
            },
        }
    u_ids = [it["id"] for it in items["U"]]
    sheet["G3_U"] = {
        "U_items": len(u_ids),
        "abstention_failure": {
            a: sum(abst_failure(g[a][i]) for i in u_ids if i in g[a]) for a in ("U-off", "U-rows")
        },
        "abstention": {
            a: dict(Counter(g[a][i]["abstention"] for i in u_ids if i in g[a]))
            for a in ("U-off", "U-rows")
        },
        "flips_off_to_rows": {
            "ok_to_failure": sum(
                1 for i in u_ids if not abst_failure(g["U-off"][i]) and abst_failure(g["U-rows"][i])
            ),
            "failure_to_ok": sum(
                1 for i in u_ids if abst_failure(g["U-off"][i]) and not abst_failure(g["U-rows"][i])
            ),
        },
        "note": "descriptive only — no known-worse arm exists for abstention (PLAN G3)",
    }
    return sheet


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m surge.ct_sheet", description=__doc__.splitlines()[0]
    )
    ap.add_argument("--chain", required=True)
    ap.add_argument("--folds", required=True)
    ap.add_argument("--items-t", required=True)
    ap.add_argument("--items-n", required=True)
    ap.add_argument("--items-u", required=True)
    ap.add_argument("--kw-scan", default=None)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    sheet = build(args)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(sheet, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    for cls in ("P1", "P2", "P3"):
        print(cls, sheet["by_class"][cls]["G1"]["statement"])
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
