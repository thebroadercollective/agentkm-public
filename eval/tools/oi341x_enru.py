"""PREREG-oi341x Rev 1 §C (session 113, lane L-PKD) — the EN/RU OUT-OF-SAMPLE ROUND's model-free steps between the
draw and the labelling: the PREFIX rule, the dry PRICE, the design-B REQUESTS and the unit SKELETON.

``prefix``    units IN DRAW ORDER (stratum, stratum_position); a unit survives when every one of its questions is in
              the merged queries (check-needs / merge drop a unit WHOLE); the round takes the first ``k`` survivors
              per side (EN side = en-en seeds + ru-en twins, RU side = ru-ru seeds + en-ru twins). A shortfall is
              REPORTED, never refilled after labels. Writes round-qids.json / round-need-groups.json (ids only).
``price``     over a DRY capture: per grading unit, the union of every chunk some READ selection selects
              (``oi341x_fliprules.read_selections`` + ``--extra ARM:SEL`` for L-KW / L-DQ's own reads); the records a
              round costs for each k in 5..8 per side; ``chosen_k`` = the largest k whose price <= ``--cap`` (fold r1-10:
              2,000); none fits -> ``chosen_k`` null (arms leave the pool in the PINNED order — a controller act).
``requests``  the design-B pool requests ``{qid, chunk_id, source}`` (``source`` = ``enru:<arm>:<selection>``) for the
              ``oi341x_topup.py build`` join (the READ ONLY chunk read, drift guard and eligibility live there).
``skeleton``  the per-unit rows ``oi341x_topup`` keys requests on (``oi341_pool_build.grading_units`` over the merged
              questions with EMPTY candidates, the NEED block in ``query``): design B has no main round, so the
              top-up planner is fed a main pool with no candidates (probed: it refuses a qid in no row).
Text-bearing files (merged queries, skeleton) stay local-only; reports carry ids and counts. No DB, no model.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oi341x_fliprules import _sels, load_capture, parse_params, read_selections  # noqa: E402

__all__ = [
    "SIDES",
    "parse_extra",
    "price",
    "requests",
    "round_prefix",
    "selections_absent_from_capture",
    "skeleton",
]

SIDES = {"en": ("en-en", "ru-en"), "ru": ("ru-ru", "en-ru")}
K_RANGE = (5, 6, 7, 8)


def _jl(p: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").split("\n") if x.strip()]


def _side(stratum: str) -> str:
    return "en" if stratum == "en-en" else "ru"


def ordered_units(index: Iterable[Mapping[str, Any]]) -> dict[str, list[str]]:
    """side -> need ids in DRAW order."""
    first: dict[str, tuple[str, int]] = {}
    for r in index:
        nid = str(r["need_id"])
        first.setdefault(nid, (str(r["stratum"]), int(r["stratum_position"])))
    out: dict[str, list[str]] = {"en": [], "ru": []}
    for nid, (st, _pos) in sorted(first.items(), key=lambda kv: (kv[1][0], kv[1][1])):
        out[_side(st)].append(nid)
    return out


def round_prefix(
    index: list[Mapping[str, Any]],
    need_groups: Mapping[str, list[str]],
    merged_qids: set[str],
    k: int,
) -> dict[str, Any]:
    if k not in K_RANGE:
        raise ValueError(f"k must be in {K_RANGE}")
    order = ordered_units(index)
    taken: dict[str, list[str]] = {}
    dropped: dict[str, list[str]] = {}
    for side, units in order.items():
        survivors = [u for u in units if all(q in merged_qids for q in need_groups[u])]
        taken[side] = survivors[:k]
        dropped[side] = [u for u in units if u not in survivors]
    pair_of = {str(r["qid"]): str(r["pair"]) for r in index}
    qids = [q for side in ("en", "ru") for u in taken[side] for q in need_groups[u]]
    by_pair: dict[str, int] = {}
    for q in qids:
        by_pair[pair_of[q]] = by_pair.get(pair_of[q], 0) + 1
    return {
        "k": k,
        "units_by_side": taken,
        "dropped_by_side": dropped,
        "shortfall_by_side": {s: max(0, k - len(taken[s])) for s in taken},
        "qids": qids,
        "queries_by_pair": dict(sorted(by_pair.items())),
        "need_groups": {u: need_groups[u] for s in taken for u in taken[s]},
    }


def _selected(
    rows: list[dict[str, Any]], reads: set[tuple[str, str]]
) -> dict[str, dict[str, set[str]]]:
    """qid -> chunk -> the ``arm:selection`` sources selecting it."""
    sels = _sels(rows)
    out: dict[str, dict[str, set[str]]] = {}
    for q, arms in sels.items():
        for arm, s in arms.items():
            for name, ids in s.items():
                if (arm, name) in reads:
                    for c in ids:
                        out.setdefault(q, {}).setdefault(c, set()).add(f"enru:{arm}:{name}")
    return out


def price(
    rows: list[dict[str, Any]],
    reads: set[tuple[str, str]],
    index: list[Mapping[str, Any]],
    need_groups: Mapping[str, list[str]],
    *,
    cap: int,
    merged_qids: set[str] | None = None,
) -> dict[str, Any]:
    """Price per k over the SURVIVING units in draw order (branch review r1 NIT 8: the prefix takes survivors, so the
    price must too); ``merged_qids`` None = every unit (tests only). REFUSES (ValueError) a read selection the
    capture cannot produce (``selections_absent_from_capture``)."""
    _refuse_absent_selections(rows, reads)
    sel = _selected(rows, reads)
    order = ordered_units(index)
    if merged_qids is not None:
        order = {
            side: [u for u in units if all(q in merged_qids for q in need_groups[u])]
            for side, units in order.items()
        }
    per_unit = {
        u: len({c for q in need_groups[u] for c in sel.get(q, {})})
        for side in order
        for u in order[side]
    }
    by_k = {k: sum(per_unit[u] for side in order for u in order[side][:k]) for k in K_RANGE}
    fits = [k for k in K_RANGE if by_k[k] <= cap]
    missing = sorted({a for a, _s in reads} - {a for r in rows for a in r["arms"]})
    return {
        "cap": cap,
        "reads": sorted(f"{a}:{s}" for a, s in reads),
        "arms_absent_from_capture": missing,
        "records_per_unit": per_unit,
        "records_by_k": by_k,
        "chosen_k": max(fits) if fits else None,
        "note": "a canary adds no record (it replaces one); the 40-pair re-grade is a separate serialised shard",
    }


def requests(
    rows: list[dict[str, Any]], reads: set[tuple[str, str]], qids: set[str]
) -> list[dict[str, str]]:
    _refuse_absent_selections(rows, reads)
    sel = _selected([r for r in rows if str(r["qid"]) in qids], reads)
    return [
        {"qid": q, "chunk_id": c, "source": ",".join(sorted(src))}
        for q in sorted(sel)
        for c, src in sorted(sel[q].items())
    ]


def skeleton(
    queries: list[Mapping[str, Any]],
    need_groups: Mapping[str, list[str]],
    needs: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    from oi341_pool_build import grading_units

    pools = [
        {
            "qid": q["qid"],
            "query": q["query"],
            "pair": q["pair"],
            "language": q.get("language") or q.get("query_language"),
            "candidates": [],
        }
        for q in queries
    ]
    return grading_units(pools, dict(need_groups), seed=113, needs=dict(needs))


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def _write_jsonl(path: Path, rows: list[Mapping[str, Any]]) -> None:
    if "local-only" not in path.parts:
        raise ValueError(f"{path}: text-bearing output must go under a local-only/ directory")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )


def _reads(args: argparse.Namespace) -> set[tuple[str, str]]:
    reads = read_selections(
        parse_params(args.prereg.read_text(encoding="utf-8")), sel_arm=args.sel_arm
    )
    for e in args.extra or []:
        reads.add(parse_extra(e))
    return reads


def parse_extra(spec: str) -> tuple[str, str]:
    """``ARM:SEL`` -> (arm, selection), split on the LAST colon: a secondary arm name carries its own "U:" prefix
    (session 114 lane L-EN, D-EN-3 — the first-colon split read "U:LLMK@5:head12" as arm "U" and selected nothing)."""
    arm, sep, name = spec.rpartition(":")
    if not sep or not arm or not name:
        raise ValueError(f"--extra {spec!r} is not ARM:SEL")
    return arm, name


def selections_absent_from_capture(
    rows: list[dict[str, Any]], reads: set[tuple[str, str]]
) -> list[str]:
    """Every READ ``arm:selection`` whose arm IS in the capture but whose selection name no capture row produces
    (session 114 plan review r1 MAJOR 1: a misspelt or unbuilt selection — e.g. L-DQ's count family routed through
    --extra — priced and requested NOTHING and read UNREADABLE later, with no refusal). An absent ARM is reported by
    ``arms_absent_from_capture`` as before; this names the selection-level class."""
    produced: dict[str, set[str]] = {}
    for q in _sels(rows).values():
        for arm, s in q.items():
            produced.setdefault(arm, set()).update(s)
    return sorted(f"{a}:{s}" for a, s in reads if a in produced and s not in produced[a])


def _refuse_absent_selections(rows: list[dict[str, Any]], reads: set[tuple[str, str]]) -> None:
    absent = selections_absent_from_capture(rows, reads)
    if absent:
        raise ValueError(
            f"selections_absent_from_capture {absent}: no capture row produces these selections of arms that ARE "
            "captured — a read that selects nothing would price as zero and read UNREADABLE"
        )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prefix")
    p.add_argument("--index", type=Path, required=True)
    p.add_argument("--need-groups", type=Path, required=True)
    p.add_argument("--merged", type=Path, required=True, help="merged queries (local-only)")
    p.add_argument("--k", type=int, required=True)
    p.add_argument("--out", type=Path, required=True, help="round.json (ids only)")
    for name in ("price", "requests"):
        q = sub.add_parser(name)
        q.add_argument("--capture", type=Path, nargs="+", required=True)
        q.add_argument("--prereg", type=Path, required=True)
        q.add_argument("--sel-arm", default="U")
        q.add_argument("--extra", nargs="*", help="ARM:SEL reads of L-KW / L-DQ's own readings")
        q.add_argument("--out", type=Path, required=True)
        if name == "price":
            q.add_argument("--index", type=Path, required=True)
            q.add_argument("--need-groups", type=Path, required=True)
            q.add_argument("--cap", type=int, default=2000)
            q.add_argument(
                "--merged", type=Path, required=True, help="merged queries: the surviving units"
            )
        else:
            q.add_argument("--round", type=Path, required=True, help="round.json from prefix")
    k = sub.add_parser("skeleton")
    k.add_argument("--merged", type=Path, required=True)
    k.add_argument("--round", type=Path, required=True)
    k.add_argument("--needs", type=Path, nargs="+", required=True)
    k.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "prefix":
            merged = {str(q["qid"]) for q in _jl(args.merged)}
            rep = round_prefix(
                _jl(args.index), json.loads(args.need_groups.read_text()), merged, args.k
            )
            _write_json(args.out, rep)
            print(json.dumps({k2: rep[k2] for k2 in ("k", "shortfall_by_side", "queries_by_pair")}))
            return 0
        if args.cmd == "price":
            rows = load_capture(args.capture)
            rep = price(
                rows,
                _reads(args),
                _jl(args.index),
                json.loads(args.need_groups.read_text()),
                cap=args.cap,
                merged_qids={str(x["qid"]) for x in _jl(args.merged)},
            )
            _write_json(args.out, rep)
            print(
                json.dumps(
                    {k2: rep[k2] for k2 in ("records_by_k", "chosen_k", "arms_absent_from_capture")}
                )
            )
            return 0
        if args.cmd == "requests":
            rnd = json.loads(args.round.read_text())
            reqs = requests(load_capture(args.capture), _reads(args), set(rnd["qids"]))
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text("".join(json.dumps(r) + "\n" for r in reqs), encoding="utf-8")
            print(json.dumps({"requests": len(reqs)}))
            return 0
        rnd = json.loads(args.round.read_text())
        keep = set(rnd["qids"])
        queries = [q for q in _jl(args.merged) if str(q["qid"]) in keep]
        needs = {str(n["need_id"]): n for p2 in args.needs for n in _jl(p2) if not n.get("refused")}
        rows = skeleton(queries, rnd["need_groups"], needs)
        _write_jsonl(args.out, rows)
        print(json.dumps({"units": len(rows)}))
        return 0
    except (ValueError, KeyError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
