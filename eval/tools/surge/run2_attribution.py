"""Run-2 attribution (session 85, Fable records review NOTE-2): which of run 2's class movements sit
on the items where the page-only regen FIRED. Report-only; frozen logs only; committed so the numbers
in the records have a reproducible source.

    PYTHONPATH=src:eval/tools python eval/tools/surge/run2_attribution.py \
        --run1 eval/reports/session-84/surge/run1/grade --run2 eval/reports/session-85/surge/run2/grade \
        --score eval/reports/session-85/surge/run2/score/report.json --out <json>
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path


def _jl(path: Path) -> list[dict]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def attribution(run1: Path, run2: Path, score: Path) -> dict:
    report = json.loads(score.read_text(encoding="utf-8"))
    c1 = report["run_a"]["per_item_classes"]
    c2 = report["run_b"]["per_item_classes"]
    raw1 = {r["unit_id"]: r for r in _jl(run1 / "raw.jsonl") if r.get("kind") != "header"}
    raw2 = {r["unit_id"]: r for r in _jl(run2 / "raw.jsonl") if r.get("kind") != "header"}
    g1 = {
        r["unit_id"]: r
        for r in _jl(run1 / "grades.jsonl")
        if "unit_id" in r and not r.get("canary")
    }
    g2 = {
        r["unit_id"]: r
        for r in _jl(run2 / "grades.jsonl")
        if "unit_id" in r and not r.get("canary")
    }
    fired = {
        u
        for u, r in raw2.items()
        if any(a.get("page_only") for a in r["post_check"].get("attempt_details", []))
    }
    out: dict = {
        "regen_fired_items": len(fired),
        "attempts_2": {
            "run1": sum(1 for r in raw1.values() if r["post_check"].get("attempts") == 2),
            "run2": sum(1 for r in raw2.values() if r["post_check"].get("attempts") == 2),
        },
        "status": {
            "run1": dict(Counter(r["status"] for r in raw1.values())),
            "run2": dict(Counter(r["status"] for r in raw2.values())),
        },
        "flips": {},
        "fired_vs_not": {},
    }
    for cls in (
        "retrieval_miss",
        "wrong_evidence",
        "hallucination",
        "incomplete",
        "citation_strip",
    ):
        a_only = [u for u in c1 if cls in c1[u] and cls not in c2.get(u, [])]
        b_only = [u for u in c2 if cls in c2[u] and cls not in c1.get(u, [])]
        out["flips"][cls] = {
            "a_only": len(a_only),
            "a_only_regen_fired": sum(u in fired for u in a_only),
            "b_only": len(b_only),
            "b_only_regen_fired": sum(u in fired for u in b_only),
        }
    for label, ids in (("fired", fired), ("not_fired", set(raw2) - fired)):
        out["fired_vs_not"][label] = {
            "n": len(ids),
            "hallucination": {
                "run1": sum("hallucination" in c1.get(u, []) for u in ids),
                "run2": sum("hallucination" in c2.get(u, []) for u in ids),
            },
            "citation_strip": {
                "run1": sum("citation_strip" in c1.get(u, []) for u in ids),
                "run2": sum("citation_strip" in c2.get(u, []) for u in ids),
            },
        }
    acc1 = [g1[u]["accuracy"] for u in fired if u in g1 and isinstance(g1[u].get("accuracy"), int)]
    acc2 = [g2[u]["accuracy"] for u in fired if u in g2 and isinstance(g2[u].get("accuracy"), int)]
    out["fired_accuracy_mean"] = {
        "run1": round(statistics.mean(acc1), 3) if acc1 else None,
        "run2": round(statistics.mean(acc2), 3) if acc2 else None,
        "n": len(acc1),
    }

    def p50(xs: list[float]) -> float | None:
        xs = sorted(xs)
        return round(xs[len(xs) // 2], 1) if xs else None

    out["completion_ms_p50"] = {
        "run1": p50([r["completion_ms"] for r in raw1.values() if r.get("completion_ms")]),
        "run2": p50([r["completion_ms"] for r in raw2.values() if r.get("completion_ms")]),
    }
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run1", required=True, type=Path)
    ap.add_argument("--run2", required=True, type=Path)
    ap.add_argument("--score", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    result = attribution(args.run1, args.run2, args.score)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
