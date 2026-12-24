"""OI-403 census — where the self-hosted grader's cap refusals sit, read from FROZEN logs only.

**Report-only** (D-IMPL-278 decision 1): readings and counts, no bar, no verdict word.

For every local grading run named on the command line (a ``grade_local`` ``header.json``) this
joins the header, the shards it graded, the lane files it wrote and the run's registry, and reads:

* per unit: the bytes of the unit exactly as ``grade_local`` sent it (``_unit_bytes``), the
  answer's chars, whether the unit was REFUSED and whether that refusal was a CAP refusal
  (``finish_reason=length`` on BOTH attempts) — with the ``content_chars`` / ``reasoning_chars``
  the refusal row names;
* per run: the unit-size distribution, where the cap-refused units sit in it (mean percentile
  rank, how many of them are among the largest units, a seeded permutation tail), and the
  RETRY-RECOVERY identity ``finish_reasons.length == 2 × cap_refused + recovered`` — a unit whose
  first draw hit the cap and whose second draw of the SAME unit finished under it;
* across runs: which ``item_id`` s were cap-refused in more than one run.

What the logs do NOT carry, recorded here so nobody reads it in: no per-reply token usage (neither
``prompt_tokens`` nor ``completion_tokens``) and no per-unit latency. A budget in TOKENS therefore
cannot be sized from these logs; the census says what they CAN say.

CLI::

    python -m surge.grade_cap_census --headers <run>/lanes/header.json … --out census.json
"""

from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from surge.citecheck import read_jsonl
from surge.grade_local import _unit_bytes

CAP_MARK = "finish_reason=length"
_CHARS_RE = re.compile(r"content_chars=(\d+) reasoning_chars=(\d+)")
PERMUTATIONS = 10_000
PERMUTATION_SEED = 0


def _pct_rank(sorted_sizes: list[int], value: int) -> float:
    """Mid-rank percentile of ``value`` in ``sorted_sizes`` (0..1)."""
    below = sum(1 for s in sorted_sizes if s < value)
    equal = sum(1 for s in sorted_sizes if s == value)
    return (below + 0.5 * equal) / len(sorted_sizes)


def _quantile(sorted_vals: list[int], q: float) -> int:
    return sorted_vals[min(len(sorted_vals) - 1, int(q * len(sorted_vals)))]


def _registry_for(shard: Path) -> Path:
    return shard.parent.parent / "registry.json"


def read_run(header_path: Path, repo: Path) -> dict[str, Any]:
    header = json.loads(header_path.read_text(encoding="utf-8"))
    shards = [repo / s for s in header["shards"]]
    registries = {_registry_for(s) for s in shards}
    if len(registries) != 1:
        raise SystemExit(f"{header_path}: shards span {len(registries)} registries")
    registry = json.loads(next(iter(registries)).read_text(encoding="utf-8"))
    units: dict[str, dict[str, Any]] = {}
    for shard in shards:
        for row in read_jsonl(shard):
            if row.get("kind") == "header":
                continue
            gid = str(row["grading_id"])
            meta = registry["units"].get(gid, {})
            units[gid] = {
                "grading_id": gid,
                "item_id": meta.get("unit_id"),
                "answerable": bool(row.get("answerable")),
                "language": row.get("language"),
                "unit_bytes": _unit_bytes(row),
                "answer_chars": len(str(row.get("answer") or "")),
                "refused": None,
            }
    lanes_dir = header_path.parent
    for lane in sorted(lanes_dir.glob("*.local.jsonl")):
        for row in read_jsonl(lane):
            gid = str(row["grading_id"])
            if gid not in units:
                raise SystemExit(f"{lane}: {gid} is in no shard of this run")
            units[gid]["refused"] = row.get("refused")
    return {"header": header, "units": units}


def summarise_run(name: str, run: dict[str, Any]) -> dict[str, Any]:
    header, units = run["header"], run["units"]
    sizes = sorted(u["unit_bytes"] for u in units.values())
    refused = [u for u in units.values() if u["refused"]]
    cap = [u for u in refused if CAP_MARK in str(u["refused"])]
    other = [u for u in refused if CAP_MARK not in str(u["refused"])]
    chars = Counter()
    for u in cap:
        m = _CHARS_RE.search(str(u["refused"]))
        chars[f"content_chars={m.group(1)} reasoning_chars={m.group(2)}" if m else "unparsed"] += 1
    ranks = [_pct_rank(sizes, u["unit_bytes"]) for u in cap]
    top_k = sorted(units.values(), key=lambda u: u["unit_bytes"], reverse=True)[: max(1, len(cap))]
    top_k_ids = {u["grading_id"] for u in top_k}
    # Seeded permutation tail: P(mean rank of a random |cap|-subset >= observed).
    all_ranks = [_pct_rank(sizes, u["unit_bytes"]) for u in units.values()]
    rng = random.Random(PERMUTATION_SEED)
    observed = statistics.fmean(ranks) if ranks else None
    tail = None
    if ranks:
        hits = sum(
            1
            for _ in range(PERMUTATIONS)
            if statistics.fmean(rng.sample(all_ranks, len(ranks))) >= observed - 1e-12
        )
        tail = hits / PERMUTATIONS
    length_hits = int(header.get("finish_reasons", {}).get("length", 0))
    recovered = length_hits - 2 * len(cap)
    largest = max(units.values(), key=lambda u: u["unit_bytes"])
    return {
        "run": name,
        "header": str(run.get("header_path")),
        "max_tokens": header.get("max_tokens"),
        "width": header.get("width"),
        "rubric_sha256": header.get("rubric_sha256"),
        "served_model": header.get("served_model"),
        "units": len(units),
        "refused": len(refused),
        "refused_cap": len(cap),
        "refused_other": len(other),
        "refused_other_reasons": sorted({str(u["refused"])[:120] for u in other}),
        "cap_refusal_chars": dict(chars),
        "finish_reasons": header.get("finish_reasons"),
        "retried": header.get("retried"),
        "length_hits": length_hits,
        "recovered_on_retry": recovered,
        "units_hitting_cap_at_attempt_1": recovered + len(cap),
        "retry_recovery_share": (
            round(recovered / (recovered + len(cap)), 4) if (recovered + len(cap)) else None
        ),
        "reasoning_replies": header.get("reasoning_replies"),
        "latency_p50_s": header.get("latency_p50_s"),
        "latency_max_s": header.get("latency_max_s"),
        "unit_bytes": {
            "p50": _quantile(sizes, 0.5),
            "p90": _quantile(sizes, 0.9),
            "p99": _quantile(sizes, 0.99),
            "max": sizes[-1],
        },
        "largest_unit": {
            "grading_id": largest["grading_id"],
            "item_id": largest["item_id"],
            "unit_bytes": largest["unit_bytes"],
            "refused": largest["refused"],
        },
        "cap_refused_mean_pct_rank": round(observed, 4) if observed is not None else None,
        "cap_refused_permutation_tail": tail,
        "cap_refused_in_top_k_largest": sum(1 for u in cap if u["grading_id"] in top_k_ids),
        "cap_refused_units": sorted(
            (
                {
                    "grading_id": u["grading_id"],
                    "item_id": u["item_id"],
                    "unit_bytes": u["unit_bytes"],
                    "answer_chars": u["answer_chars"],
                    "language": u["language"],
                    "answerable": u["answerable"],
                    "pct_rank": round(_pct_rank(sizes, u["unit_bytes"]), 4),
                }
                for u in cap
            ),
            key=lambda d: -d["unit_bytes"],
        ),
    }


def census(headers: list[Path], repo: Path) -> dict[str, Any]:
    runs = []
    per_item: dict[str, list[str]] = {}
    for h in headers:
        run = read_run(h, repo)
        run["header_path"] = h
        name = str(h.parent.parent if h.parent.name == "lanes" else h.parent)
        summary = summarise_run(name, run)
        runs.append(summary)
        for u in summary["cap_refused_units"]:
            per_item.setdefault(str(u["item_id"]), []).append(name)
    repeated = {k: v for k, v in sorted(per_item.items()) if len(v) > 1}
    return {
        "kind": "oi403_grade_cap_census",
        "report_only": "D-IMPL-278 decision 1 — readings, no bar, no verdict",
        "not_in_the_logs": [
            "per-reply prompt_tokens / completion_tokens (no usage block was recorded)",
            "per-unit latency (only run-level p50 / max)",
        ],
        "runs": runs,
        "totals": {
            "units": sum(r["units"] for r in runs),
            "refused_cap": sum(r["refused_cap"] for r in runs),
            "refused_other": sum(r["refused_other"] for r in runs),
            "units_hitting_cap_at_attempt_1": sum(
                r["units_hitting_cap_at_attempt_1"] for r in runs
            ),
            "recovered_on_retry": sum(r["recovered_on_retry"] for r in runs),
        },
        "items_cap_refused_in_more_than_one_run": repeated,
        "distinct_items_cap_refused": len(per_item),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m surge.grade_cap_census")
    ap.add_argument("--headers", nargs="+", required=True, type=Path)
    ap.add_argument("--repo", type=Path, default=Path("."))
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    result = census(list(args.headers), args.repo)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(json.dumps(result["totals"], sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI
    sys.exit(main())
