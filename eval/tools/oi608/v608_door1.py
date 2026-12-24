"""OI-608 V608 — the DOOR-1 CONSENSUS COUNTER (plan eval/reports/session-128/v608/PLAN.txt r1 s3 DOOR 1; review NIT-6).

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/oi608/v608_door1.py --key <key path> \
        --run-root <L-608V root> [--run-root ...] [--out-json <file outside the run root>]

After each 40-document chunk is run and rated by A and B: STOP starting documents when, on A AND B CONSENSUS labels only,
loops (<= 4 per document) >= 145 AND goods (<= 5 per document) >= 40 on >= 6 GOODS documents (the documents holding a
consensus good — NIT-6's wording, p02's ``len(cons_g) >= 6``); else at 200 CUT documents (documents with >= 1 first-call
2,048 capture — counted from capture FILE NAMES only, never opened); the leg's other stops (batch exhausted, the meter) are
the leg's.

BLIND TO THE ANALYZER (plan s7 row 9): this module reads the KEY's role / document per item and the A / B rating files —
never a capture file's contents, never an analyzer verdict, and it imports no analyzer code (a test runs it in a fresh
process and asserts ``km.ingest.response_analyzer`` was never imported). The C / Fable ratings are not read either (the
stop reads consensus BEFORE adjudication). Counts only on stdout.
Exit codes: 0 STOP (strata or cut documents), 10 CONTINUE, 3 refused, 2 usage.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path
from typing import Any

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oi608 import heldout_common as hc  # noqa: E402
from oi608 import v608_common as vc  # noqa: E402

EXIT_STOP, EXIT_CONTINUE = 0, 10


def cut_documents(run_roots: list[Path]) -> int:
    """Documents with >= 1 first-call (2,048) capture — by FILE NAME only (the capture's contents are never read)."""
    shas: set[str] = set()
    for r in run_roots:
        d = r / "local-only" / "cut-bodies"
        for p in d.rglob("*.json") if d.is_dir() else []:  # V2: cut-bodies/<doc id>/<capture>
            c = vc.capture_name(p.name)
            if c and c["budget"] == vc.FIRST_BUDGET:
                shas.add(c["sha"])
    return len(shas)


def count(
    key: dict[str, Any], ratings_dirs: dict[str, Path], run_roots: list[Path]
) -> dict[str, Any]:
    roles = {i: it["role"] for i, it in key["items"].items()}
    ab_ids = {i for b in key["batches"].values() if b["kind"] == "AB" for i in b["ids"]}
    if ab_ids != set(roles):
        raise vc.V608Refused("the key's A/B batches do not cover its items")
    rs = {r: vc.load_rater_dir(ratings_dirs[r], r, ab_ids) for r in vc.RATERS_AB}
    cons_l: collections.Counter[str] = collections.Counter()
    cons_g: collections.Counter[str] = collections.Counter()
    excluded = 0
    for i, role in roles.items():
        if role != "H":
            continue
        c = hc_item_class(rs["A"][i], rs["B"][i])
        doc = str(key["items"][i]["doc"])
        if c == "LOOP":
            cons_l[doc] += 1
        elif c == "GOOD":
            cons_g[doc] += 1
        else:
            excluded += 1
    loops = sum(min(v, vc.L_CAP_PER_DOC) for v in cons_l.values())
    goods = sum(min(v, vc.G_CAP_PER_DOC) for v in cons_g.values())
    cut_docs = cut_documents(run_roots)
    strata = (
        loops >= vc.DOOR1_LOOPS and goods >= vc.DOOR1_GOODS and len(cons_g) >= vc.DOOR1_GOODS_DOCS
    )
    stop = "strata" if strata else ("cut_documents" if cut_docs >= vc.DOOR1_CUT_DOCS else None)
    return {
        "h_items_rated": sum(1 for r in roles.values() if r == "H"),
        "consensus_loops_capped": loops,
        "consensus_goods_capped": goods,
        "goods_documents": len(cons_g),
        "loop_documents": len(cons_l),
        "ab_excluded": excluded,
        "cut_documents": cut_docs,
        "thresholds": {
            "loops": vc.DOOR1_LOOPS,
            "goods": vc.DOOR1_GOODS,
            "goods_documents": vc.DOOR1_GOODS_DOCS,
            "cut_documents": vc.DOOR1_CUT_DOCS,
        },
        "stop": stop,
    }


def hc_item_class(a: dict[str, Any], b: dict[str, Any]) -> str:
    """score_heldout.item_class's rule (both runaway -> LOOP; both new-content / complete -> GOOD; else EXCLUDED), read
    through heldout_common's closed vocabularies — no analyzer import."""
    good = ("new-content", "complete")
    if a["q3"] == "runaway" and b["q3"] == "runaway":
        return "LOOP"
    if a["q3"] in good and b["q3"] in good:
        return "GOOD"
    assert a["q3"] in hc.Q3_STATES and b["q3"] in hc.Q3_STATES
    return "EXCLUDED"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi608-v608-door1", description=__doc__)
    ap.add_argument("--key", required=True)
    ap.add_argument("--run-root", action="append", required=True)
    ap.add_argument("--out-json", default=None)
    a = ap.parse_args(argv)
    roots = [Path(r) for r in a.run_root]
    if a.out_json and any(Path(a.out_json).resolve().is_relative_to(r.resolve()) for r in roots):
        print("REFUSE: --out-json lies inside a run root", file=sys.stderr)
        return 3
    try:
        key = vc.load_json(Path(a.key))
        blind = Path(key["blind_dir"])
        res = count(key, {r: blind / key["rater_dirs"][r] for r in vc.RATERS_AB}, roots)
    except vc.V608Refused as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 3
    text = json.dumps(res, sort_keys=True)
    if a.out_json:
        Path(a.out_json).write_text(text + "\n", encoding="utf-8")
    print(text)
    print(f"DOOR-1: {'STOP (' + res['stop'] + ')' if res['stop'] else 'CONTINUE'}")
    return EXIT_STOP if res["stop"] else EXIT_CONTINUE


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
