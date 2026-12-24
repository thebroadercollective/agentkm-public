"""Session 113 lane L-DQ — the PASSAGE-COUNT family (owner ruling R-113-5; PLAN row 2b + Fable plan-review r1 fold 2).

REPORT-ONLY (no verdict, no bar). Pure: reads a frozen rp_capture capture (JSONL), the folded pack, the merged labelling
pool and the need groups; no database, no model.

Selections per arm, all from the arm's reranked list (score >= tau = ``elig``, rerank order):
  headN   elig[:N] for N in COUNTS (head12 = today's keep_top)
  headDF  elig[:|docfirst38|] — the SAME passage count as document_first (R-113-5's comparator)
  ordN    the ORDER control: head12 + a SEEDED draw of (|headN| - 12) from elig[12:] — the same count, still inside tau,
          the reranker's order ignored past 12. AVAILABLE only where |elig| > N (else headN == the whole >= tau list and
          any draw inside tau IS headN): unavailable questions are listed, never scored.
  fillN   COUNT-WITHOUT-TAU: head12 + (|headN| - 12) seeded members of the arm's POOL outside head12 (below-tau members
          included). It separates "the tau-cut passages" from "random pool members" — NOT an order control. Report-only
          and NOT requested for labels (fold 2; the order control above replaces it).
Construct limits, stated: headN is a superset of head12, so headN vs head12 cannot read worse (its harm side is
unreadable in retrieval recall — the harm of more passages lives in the answer). headN saturates at the tau cut: where
|elig| <= N the count dial IS tau (lane L-CAL's lever), not keep_top — each line carries its n_available.
"""

from __future__ import annotations

import hashlib
import json
import random
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

COUNTS = (16, 20, 24, 38)
ARMS = ("T10", "U", "U75e", "U95e", "U120e", "U150e")
KEEP_TOP = 12
#: the selections a reading consumes -> labelled in the top-up (fillN is report-only)
REQUESTED = ("headDF", *(f"head{n}" for n in COUNTS), *(f"ord{n}" for n in COUNTS))


def _rng(tag: str, qid: str, arm: str, n: int) -> random.Random:
    return random.Random(
        int(hashlib.sha256(f"{tag}|{qid}|{arm}|{n}".encode()).hexdigest()[:16], 16)
    )


def selections(
    rec: Mapping[str, Any], chunks: Mapping[str, Any], *, qid: str, arm: str
) -> dict[str, Any]:
    """Every count-family selection of one arm's frozen record; ``ordN`` is None where unavailable."""
    from rp_readings import select

    base = select(rec, chunks, qid=qid, arm=arm)
    tau = float(rec["tau"])
    elig = [str(c) for c, s in rec["reranked"] if float(s) >= tau]
    head12 = elig[:KEEP_TOP]
    out: dict[str, Any] = {
        "head12": head12,
        "docfirst38": base["docfirst38"],
        "headDF": elig[: len(base["docfirst38"])],
    }
    rest_pool = [str(c) for c in rec["wire"] if str(c) not in set(head12)]
    for n in COUNTS:
        head_n = elig[:n]
        k = len(head_n) - len(head12)
        out[f"head{n}"] = head_n
        out[f"ord{n}"] = (
            head12 + _rng("ord", qid, arm, n).sample(elig[KEEP_TOP:], k) if len(elig) > n else None
        )
        out[f"fill{n}"] = head12 + _rng("fill", qid, arm, n).sample(
            rest_pool, min(k, len(rest_pool))
        )
    return out


def all_selections(capture: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    return {
        (str(r["qid"]), a): selections(r["arms"][a], r["chunks"], qid=str(r["qid"]), arm=a)
        for r in capture
        for a in ARMS
        if a in r["arms"]
    }


def requests(
    capture: list[Mapping[str, Any]], judged: set[tuple[str, str]]
) -> list[dict[str, str]]:
    """Selected-but-unjudged ``{qid, chunk_id, source}`` for the REQUESTED selections (source ``dq:<arm>:<sel>``) —
    the same row shape rp_topup_requests emits, so both files feed ``oi341x_topup.py build --requests``."""
    out = []
    for (q, a), sels in sorted(all_selections(capture).items()):
        for name in REQUESTED:
            for c in sels.get(name) or []:
                if (q, c) not in judged:
                    out.append({"qid": q, "chunk_id": c, "source": f"dq:{a}:{name}"})
    return out


def _band(a: Mapping[str, Any], b: Mapping[str, Any], qs: list[str]) -> dict[str, Any]:
    from rp_readings import compare

    ex = compare(a, b, qs, field="exact")
    return {
        "n_questions": len(qs),
        "exact": {
            k: ex[k]
            for k in ("n", "better", "worse", "equal", "mean_delta", "better_ids", "worse_ids")
        },
        "unreadable": len(ex["unreadable"]),
        "ceiling_max_better": sum(
            1 for q in qs if a[q]["upper"] is not None and a[q]["upper"] > b[q]["lower"]
        ),
        "floor_max_worse": sum(
            1 for q in qs if a[q]["lower"] is not None and a[q]["lower"] < b[q]["upper"]
        ),
    }


def readings(
    capture: list[Mapping[str, Any]],
    pack: list[Mapping[str, Any]],
    merged_pool: list[Mapping[str, Any]],
    need_groups: Mapping[str, list[str]],
    *,
    population: str,
) -> dict[str, Any]:
    from rp_readings import judged_pairs, recall_band, relevant_units

    judged = judged_pairs(merged_pool, need_groups)
    items = {str(i["id"]): i for i in pack}
    sels = all_selections(capture)
    rows = {str(r["qid"]): r for r in capture if str(r["qid"]) in items}
    bands: dict[tuple[str, str], dict[str, Any]] = {}
    for (q, a), ss in sels.items():
        if q not in rows:
            continue
        units = relevant_units(items[q], population=population)
        for name, ids in ss.items():
            if ids is not None:
                bands.setdefault((a, name), {})[q] = recall_band(
                    q, ids, units, rows[q]["chunks"], judged
                )
    out: dict[str, Any] = {}
    qids = sorted(rows)
    for a in ARMS:
        if (a, "head12") not in bands:
            continue
        for n in COUNTS:
            active = [q for q in qids if sels[(q, a)][f"head{n}"] != sels[(q, a)]["head12"]]
            avail = [q for q in active if sels[(q, a)][f"ord{n}"] is not None]
            out[f"{a}.head{n}_vs_head12"] = _band(
                bands[(a, f"head{n}")], bands[(a, "head12")], active
            )
            out[f"{a}.head{n}_vs_ord{n}"] = _band(
                bands[(a, f"head{n}")], bands.get((a, f"ord{n}"), {}), avail
            ) | {
                "n_available": len(avail),
                "unavailable_active": sorted(set(active) - set(avail)),
            }
            out[f"{a}.head{n}_vs_fill{n}_count_without_tau"] = _band(
                bands[(a, f"head{n}")], bands[(a, f"fill{n}")], active
            ) | {"report_only": True}
            out[f"{a}.passages_mean.head{n}"] = sum(
                len(sels[(q, a)][f"head{n}"]) for q in qids
            ) / len(qids)
        act = [q for q in qids if set(sels[(q, a)]["docfirst38"]) != set(sels[(q, a)]["headDF"])]
        out[f"{a}.docfirst38_vs_headDF"] = _band(
            bands[(a, "docfirst38")], bands[(a, "headDF")], act
        ) | {"active_ids": act}
        out[f"{a}.passages_mean.head12"] = sum(len(sels[(q, a)]["head12"]) for q in qids) / len(
            qids
        )
        out[f"{a}.passages_mean.docfirst38"] = sum(
            len(sels[(q, a)]["docfirst38"]) for q in qids
        ) / len(qids)
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse

    def _jl(p: Path) -> list[dict[str, Any]]:
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]

    ap = argparse.ArgumentParser(description="L-DQ passage-count family (report-only)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("readings", "requests"):
        p = sub.add_parser(name)
        p.add_argument("--capture", type=Path, required=True)
        p.add_argument("--merged-pool", type=Path, required=True)
        p.add_argument("--need-groups", type=Path, required=True)
        p.add_argument("--out", type=Path, required=True)
        if name == "readings":
            p.add_argument("--pack", type=Path, required=True)
    args = ap.parse_args(argv)
    from rp_readings import judged_pairs

    cap, pool = _jl(args.capture), _jl(args.merged_pool)
    ng = json.loads(args.need_groups.read_text(encoding="utf-8"))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.cmd == "requests":
        rows = requests(cap, judged_pairs(pool, ng))
        args.out.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        print(json.dumps({"requests": len(rows)}))
        return 0
    pack = _jl(args.pack)
    rep = {
        "report_only": True,
        "populations": {
            pop: readings(cap, pack, pool, ng, population=pop) for pop in ("all_judged", "on_pair")
        },
    }
    args.out.write_text(json.dumps(rep, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"lines": len(rep["populations"]["all_judged"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
