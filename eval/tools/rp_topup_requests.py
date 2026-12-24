"""Session 112 lane L-RP — B3: the INPUT ADAPTER for lane L-PKL's top-up round (eval/tools/oi341x_topup.py).

PLAN rev 2 row 2 (D) + FR1-5 / FR1-6. Lane L-PKL's ``oi341x_topup.py build`` already does the top-up POOL side (need-unit
re-keying, already-judged exclusion, duplicate collapse, the READ ONLY chunk join, the ``labelling_round`` stamp,
the disjoint-pair refusal at ``merge-pool``). This module does NOT duplicate it: it only EMITS the request list that
tool consumes — JSONL ``{qid, chunk_id, source}`` — from this lane's two input classes, every row source-tagged:

1. ``selected`` — every chunk SELECTED by any arm of the frozen capture 1 (``rp_capture.py``), under every
   (arm, selection) some named reading consumes (``rp_readings.READ_SELECTIONS``), that the judged set does not hold. ``source`` = ``rp:<arm>:<selection>``
   (duplicates across arms collapse in ``oi341x_topup.plan_topup``, which unions their sources).
2. ``supplied`` — the S_kg / S_tr pool-only additions at depth 5 (``oi341_pool_build`` supplied-slot files,
   ``{qid, chunk_ids}`` / ``{qid, language, chunk_ids}``), which no arm selects (the kg arm is off in every arm).
   ``source`` = ``s_kg`` / ``s_tr:<language>``.

And, SEPARATELY (never a request — ``plan_topup`` would exclude an already-judged pair, and ``merge-pool`` would refuse
it), the BLIND RE-LABEL SAMPLE (FR1-6): ~30 already-judged ``(row key, chunk_id)`` pairs, grade-stratified, copied from
the main labelling pool rows into their own pool file stamped ``labelling_round = "relabel-1"``. The controller shards
it together with the top-up pool (unmarked to the labellers) and MUST split its pass-1 records out before the fold
(``relabel_pairs`` is written for that); ``rp_readings.agreement`` reads them. Text stays local-only.

Pure except the file I/O of the CLI. No database, no model.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

__all__ = ["relabel_sample", "selected_requests", "split_relabel", "supplied_requests"]

SUPPLIED_DEPTH = 5  # oi341_pool_build.S_TR_DEPTH / S_KG_DEPTH
RELABEL_ROUND = "relabel-1"


def selected_requests(
    capture: Iterable[Mapping[str, Any]],
    judged: set[tuple[str, str]],
    *,
    tau: float | None = None,
) -> list[dict[str, str]]:
    """Class 1: selected-but-unjudged ``(qid, chunk_id)`` of every arm and selection of a frozen capture. ``tau`` re-selects
    the frozen scores at another cutoff (rp_readings.select; None = the capture's recorded tau)."""
    from rp_readings import READ_SELECTIONS, SELECTIONS, select

    out: list[dict[str, str]] = []
    for row in capture:
        qid = str(row["qid"])
        for arm, rec in sorted(row["arms"].items()):
            sels = select(rec, row["chunks"], qid=qid, arm=arm, tau=tau)
            for name in SELECTIONS:
                if (arm, name) not in READ_SELECTIONS:
                    continue  # no named reading consumes this selection (NIT 11)
                for cid in sels[name]:
                    if (qid, cid) not in judged:
                        out.append({"qid": qid, "chunk_id": cid, "source": f"rp:{arm}:{name}"})
    return out


def supplied_requests(
    s_kg: Iterable[Mapping[str, Any]] = (),
    s_tr: Iterable[Mapping[str, Any]] = (),
    *,
    depth: int = SUPPLIED_DEPTH,
) -> list[dict[str, str]]:
    """Class 2: the S_kg / S_tr depth-``depth`` pool-only additions, source-tagged."""
    out: list[dict[str, str]] = []
    for r in s_kg:
        for cid in list(r["chunk_ids"])[:depth]:
            out.append({"qid": str(r["qid"]), "chunk_id": str(cid), "source": "s_kg"})
    for r in s_tr:
        for cid in list(r["chunk_ids"])[:depth]:
            out.append(
                {"qid": str(r["qid"]), "chunk_id": str(cid), "source": f"s_tr:{r['language']}"}
            )
    return out


def relabel_sample(
    main_pool: list[Mapping[str, Any]],
    grades: Mapping[tuple[str, str], int],
    *,
    n: int = 30,
    seed: int = 112,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The blind re-label sample: ``n`` already-graded pairs, stratified over grades 0..3 (round-robin over the grade
    strata, seeded), copied from the main labelling pool rows. Returns (pool rows, the pair list with the ORIGINAL
    grade — the controller keeps that list away from the labellers)."""
    cand_of = {
        (str(r["qid"]), str(c["chunk_id"])): (r, c)
        for r in main_pool
        for c in r.get("candidates", [])
    }
    strata: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for key, g in sorted(grades.items()):
        if key in cand_of:
            strata[int(g)].append(key)
    rng = random.Random(seed)
    for keys in strata.values():
        rng.shuffle(keys)
    chosen: list[tuple[str, str]] = []
    order = sorted(strata)
    while len(chosen) < n and any(strata[g] for g in order):
        for g in order:
            if strata[g] and len(chosen) < n:
                chosen.append(strata[g].pop())
    rows: dict[str, dict[str, Any]] = {}
    for key in chosen:
        base, cand = cand_of[key]
        row = rows.setdefault(
            key[0],
            {
                k: base[k]
                for k in (
                    "qid",
                    "query",
                    "language",
                    "pair",
                    "need_id",
                    "member_qids",
                    "member_queries",
                )
                if k in base
            }
            | {"labelling_round": RELABEL_ROUND, "candidates": []},
        )
        row["candidates"].append({**cand, "labelling_round": RELABEL_ROUND, "sources": ["relabel"]})
    out_rows = [rows[k] for k in sorted(rows)]
    for r in out_rows:
        r["pool_size"] = len(r["candidates"])
    pairs = [{"qid": q, "chunk_id": c, "original_grade": int(grades[(q, c)])} for q, c in chosen]
    return out_rows, pairs


def split_relabel(
    records: Iterable[Mapping[str, Any]], pairs: Iterable[Mapping[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(re-label records, the rest): the top-up round's pass-1 records with the blind re-label pairs taken OUT, so the
    fold never sees a second grade for a pair the main round already judged (``merge-pool`` refuses the overlap in the
    POOL; this is the same rule for the RECORDS)."""
    keys = {(str(p["qid"]), str(p["chunk_id"])) for p in pairs}
    relabel: list[dict[str, Any]] = []
    rest: list[dict[str, Any]] = []
    for r in records:
        (relabel if (str(r.get("qid")), str(r.get("chunk_id"))) in keys else rest).append(dict(r))
    return relabel, rest


def _read_jsonl(path: Path | None) -> list[dict[str, Any]]:
    if path is None:
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in rows)
    path.write_text(data, encoding="utf-8")
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def main(argv: list[str] | None = None) -> int:
    from rp_readings import judged_pairs

    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser(
        "requests", help="classes 1 + 2 -> the oi341x_topup.py build --requests file"
    )
    q.add_argument("--capture", type=Path, help="rp_capture.py capture output (capture 1)")
    q.add_argument(
        "--labelling-pool",
        type=Path,
        required=True,
        help="the MAIN labelling pool (the judged set)",
    )
    q.add_argument("--need-groups", type=Path, required=True)
    q.add_argument("--s-kg", type=Path)
    q.add_argument("--s-tr", type=Path)
    q.add_argument("--out", type=Path, required=True)
    q.add_argument("--report", type=Path, required=True)
    q.add_argument(
        "--tau",
        type=float,
        default=None,
        help="re-select the frozen scores at this cutoff (default: the capture's recorded tau)",
    )
    r = sub.add_parser("relabel", help="the blind re-label sample pool (local-only; never merged)")
    r.add_argument("--labelling-pool", type=Path, required=True)
    r.add_argument(
        "--silver", type=Path, required=True, help="the fold's graded silver records (all grades)"
    )
    r.add_argument("--n", type=int, default=30)
    r.add_argument("--seed", type=int, default=112)
    r.add_argument("--out", type=Path, required=True, help="relabel pool rows (text: local-only)")
    r.add_argument(
        "--pairs-out",
        type=Path,
        required=True,
        help="pairs + ORIGINAL grades (keep from labellers)",
    )
    r.add_argument("--report", type=Path, required=True)
    sp = sub.add_parser(
        "split", help="take the re-label pairs' records OUT of the top-up pass-1 records"
    )
    sp.add_argument("--records", type=Path, required=True)
    sp.add_argument("--pairs", type=Path, required=True)
    sp.add_argument("--relabel-out", type=Path, required=True)
    sp.add_argument("--rest-out", type=Path, required=True)
    sp.add_argument("--report", type=Path, required=True)
    args = ap.parse_args(argv)
    if args.cmd == "split":
        relabel, rest = split_relabel(_read_jsonl(args.records), _read_jsonl(args.pairs))
        report = {
            "relabel_records": len(relabel),
            "rest_records": len(rest),
            "relabel_sha256": _write_jsonl(args.relabel_out, relabel),
            "rest_sha256": _write_jsonl(args.rest_out, rest),
        }
    elif args.cmd == "requests":
        need_groups = json.loads(args.need_groups.read_text(encoding="utf-8"))
        judged = judged_pairs(_read_jsonl(args.labelling_pool), need_groups)
        sel = (
            selected_requests(_read_jsonl(args.capture), judged, tau=args.tau)
            if args.capture
            else []
        )
        sup = supplied_requests(_read_jsonl(args.s_kg), _read_jsonl(args.s_tr))
        rows = sel + sup
        report: dict[str, Any] = {
            "selected_requests": len(sel),
            "tau_override": args.tau,
            "supplied_requests": len(sup),
            "by_source": dict(sorted(Counter(r["source"] for r in rows).items())),
            "distinct_pairs": len({(r["qid"], r["chunk_id"]) for r in rows}),
            "out_sha256": _write_jsonl(args.out, rows),
        }
    else:
        if "local-only" not in args.out.parts:
            print(
                f"REFUSED: relabel --out {args.out} carries candidate text — write it under local-only/",
                file=sys.stderr,
            )
            return 2
        grades = {
            (str(x["qid"]), str(x["chunk_id"])): int(x["grade"]) for x in _read_jsonl(args.silver)
        }
        rows, pairs = relabel_sample(
            _read_jsonl(args.labelling_pool), grades, n=args.n, seed=args.seed
        )
        report = {
            "sampled_pairs": len(pairs),
            "by_original_grade": dict(
                sorted(Counter(str(p["original_grade"]) for p in pairs).items())
            ),
            "out_sha256": _write_jsonl(args.out, rows),
            "pairs_sha256": _write_jsonl(args.pairs_out, pairs),
        }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
