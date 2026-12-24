"""OI-608 V608 — the rater-C and Fable-adjudicator LIST BUILDERS + the capture PARITY door (plan
eval/reports/session-128/v608/PLAN.txt r1 s1 KEPT / s4 LABEL / s6 C7).

    # after Door 1 and the last A + B batch: the items whose A/B label the analyzer CONTRADICTS -> rater C
    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/oi608/v608_lists.py c-list --key <key path> --items-log <log> \
        --marker-calls N
    # after every C batch: the items C left in disagreement + the 15 controls (Fable's calibration, mixed in) -> Fable
    ... v608_lists.py f-list --key <key path> --items-log <log> --marker-calls N
    # after every Fable batch: adjudication complete -> the disputed items' close lines
    ... v608_lists.py close-f --key <key path> --items-log <log> --marker-calls N
(``--items-log`` REQUIRED since OI-644, session 130.)

C LIST = every H item whose item_class(A, B) is LOOP and the analyzer APPROVES, or GOOD and it BLOCKS (an EXCLUDED item is
never routed: it already leaves both populations). F LIST = every C-list item whose C label does not AGREE with the
analyzer (approve <=> GOOD, block <=> LOOP; a C 'redundant' does not agree), plus the 15 K1 / K2 controls ONCE (the
adjudicator's calibration — mixed in, indistinguishable). Each list is written as 15-row batches (``batch-cNNN.json`` /
``batch-fNNN.json``; rows {id, image_path, text_path} only — the SAME blind item files A and B read) and recorded in the key.
Rater C and the adjudicator are blind to the analyzer's verdict and to every other label: a batch file carries no label,
no verdict and no role. The analyzer verdict is READ through the PARITY door: the pinned analyzer is re-run over the
captured body and must equal the verdict the capture recorded at harvest time, with the body sha re-computed.
Counts only on stdout. Exit codes: 0 built, 3 refused, 2 usage.
"""

from __future__ import annotations

import argparse
import collections
import json
import random
import sys
from pathlib import Path
from typing import Any

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oi608 import heldout_common as hc  # noqa: E402
from oi608 import score_heldout as sh  # noqa: E402
from oi608 import v608_blind as vb  # noqa: E402
from oi608 import v608_common as vc  # noqa: E402


def parity_verdict(item: dict[str, Any]) -> dict[str, Any]:
    """The analyzer's mapping for ONE H item, after asserting (i) the capture's body hashes to the key's body_sha256 and
    to its own recorded sha, (ii) the rater text re-derived from that body hashes to the key's text_sha256, and (iii) the
    analyzer the process loaded, re-run on the body, equals the verdict the capture recorded. REFUSES on any difference."""
    from km.ingest.response_analyzer import figure_cut_verdict

    cap = vc.load_json(Path(item["run_root"]) / item["capture"])
    body = cap.get("body") or ""
    if vc.sha256_text(body) != cap.get("body_sha256") or cap.get("body_sha256") != item.get(
        "body_sha256"
    ):
        raise vc.V608Refused(
            "capture body_sha256 parity failed (the analyzer input is not the captured string)"
        )
    if vc.sha256_text(hc.rater_text(body)[0]) != item.get("text_sha256"):
        raise vc.V608Refused("the rated text is not the rater-text form of the captured body")
    if not vc.usable(cap):
        raise vc.V608Refused("a rated item's capture is not a guard-passing first-call cut")
    got = json.loads(
        json.dumps(figure_cut_verdict(body, "figure", cap.get("finish_reason")), sort_keys=True)
    )
    if got != cap.get("analyzer"):
        raise vc.V608Refused("re-computed analyzer verdict != the verdict the capture recorded")
    return got


def approvals(key: dict[str, Any]) -> dict[str, bool]:
    """id -> the analyzer APPROVES, for every H item (through the parity door)."""
    return {
        i: parity_verdict(it)["verdict"] == "approve"
        for i, it in sorted(key["items"].items())
        if it["role"] == "H"
    }


def ab_ratings(key: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    blind = Path(key["blind_dir"])
    ids = {i for b in key["batches"].values() if b["kind"] == "AB" for i in b["ids"]}
    if ids != set(key["items"]):
        raise vc.V608Refused("the key's A/B batches do not cover its items")
    return {r: vc.load_rater_dir(blind / key["rater_dirs"][r], r, ids) for r in vc.RATERS_AB}


def c_selection(approve: dict[str, bool], ab: dict[str, dict[str, dict[str, Any]]]) -> list[str]:
    return sorted(
        i for i, ok in approve.items() if vc.contradicts(sh.item_class(ab["A"][i], ab["B"][i]), ok)
    )


def f_selection(
    approve: dict[str, bool], c_ids: list[str], c: dict[str, dict[str, Any]]
) -> list[str]:
    return sorted(i for i in c_ids if vc.single_class(c[i]["q3"]) != vc.implied_class(approve[i]))


def _write(key: dict[str, Any], kind: str, ids: list[str], salt: str) -> list[str]:
    """The C / Fable batches through ``v608_common.assign_batches_capped`` keyed on ``image_key`` (branch review r1 MINOR-1;
    gate 15: build_blind.assign_batches could exceed 15 rows on some orders): no image twice in a batch — a K2 control and
    its disputed SOURCE item (one figure) never share a Fable batch — and never more than 15 rows."""
    blind = Path(key["blind_dir"])
    order = [{"id": i, "path": key["items"][i]["image_key"]} for i in sorted(ids)]
    random.Random(f"{key['nonce']}:{salt}").shuffle(order)
    names = []
    for j, part in enumerate(vc.assign_batches_capped(order, size=vc.BATCH_SIZE), start=1):
        bid = f"{kind.lower()}{j:03d}"
        part_ids = [x["id"] for x in part]
        vb.write_batch(blind, bid, part_ids)
        key["batches"][bid] = {"kind": kind, "ids": sorted(part_ids)}
        names.append(bid)
    return names


def build_c(key_path: Path, items_log: Path, *, marker_calls: int) -> dict[str, Any]:
    """The C list; every H item NOT routed to C has its final label now (A/B, uncontradicted) -> its ``close`` line is
    appended to the items-checked log FIRST (a close of an item never checked refuses, and nothing is written)."""
    from oi608 import v608_items as vi

    key = vc.load_json(key_path)
    if key.get("c_items") is not None:
        raise vc.V608Refused("the C list is already built")
    ab = ab_ratings(key)
    approve = approvals(key)
    ids = c_selection(approve, ab)
    closed = vi.append_closes(
        key, set(approve) - set(ids), items_log=Path(items_log), marker_calls=marker_calls
    )
    names = _write(key, "C", ids, "c")
    key["c_items"] = ids
    key_path.write_text(json.dumps(key, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    cls = collections.Counter(sh.item_class(ab["A"][i], ab["B"][i]) for i in ids)
    return {
        "c_items": len(ids),
        "by_ab_class": dict(cls),
        "closed_after_ab": closed,
        "batches": len(names),
        "key_sha256": vc.sha256_file(key_path),
    }


def build_f(key_path: Path, items_log: Path, *, marker_calls: int) -> dict[str, Any]:
    """The Fable list; every C item C settled (its class AGREES with the analyzer) is final -> closed first."""
    from oi608 import v608_items as vi

    key = vc.load_json(key_path)
    if key.get("c_items") is None:
        raise vc.V608Refused("the C list is not built yet")
    if key.get("f_items") is not None:
        raise vc.V608Refused("the Fable list is already built")
    blind = Path(key["blind_dir"])
    c = vc.load_rater_dir(blind / key["rater_dirs"]["C"], "C", set(key["c_items"]))
    approve = approvals(key)
    disputed = f_selection(approve, key["c_items"], c)
    ctrl = sorted(i for i, it in key["items"].items() if it["role"] in ("K1", "K2"))
    if len(ctrl) != vc.K1_N + vc.K2_N:
        raise vc.V608Refused(f"the key holds {len(ctrl)} controls, not {vc.K1_N + vc.K2_N}")
    ids = sorted(set(disputed) | set(ctrl))
    closed = vi.append_closes(
        key,
        set(key["c_items"]) - set(disputed),
        items_log=Path(items_log),
        marker_calls=marker_calls,
    )
    names = _write(key, "F", ids, "f")
    key["f_items"] = ids
    key["f_disputed"] = disputed
    key_path.write_text(json.dumps(key, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return {
        "f_items": len(ids),
        "disputed": len(disputed),
        "closed_after_c": closed,
        "controls": len(ctrl),
        "batches": len(names),
        "key_sha256": vc.sha256_file(key_path),
    }


def close_f(key_path: Path, items_log: Path, *, marker_calls: int) -> dict[str, Any]:
    """Adjudication COMPLETE: every Fable rating present -> a ``close`` line per disputed item (its label is final)."""
    from oi608 import v608_items as vi

    key = vc.load_json(key_path)
    if key.get("f_items") is None:
        raise vc.V608Refused("the Fable list is not built yet")
    if key.get("f_closed"):
        raise vc.V608Refused("the Fable items are already closed")
    blind = Path(key["blind_dir"])
    vc.load_rater_dir(
        blind / key["rater_dirs"]["F"], "F", set(key["f_items"])
    )  # refuses an unrated item
    closed = vi.append_closes(
        key, key["f_disputed"], items_log=Path(items_log), marker_calls=marker_calls
    )
    key["f_closed"] = True
    key_path.write_text(json.dumps(key, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return {"closed_after_f": closed, "key_sha256": vc.sha256_file(key_path)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi608-v608-lists", description=__doc__)
    ap.add_argument("cmd", choices=("c-list", "f-list", "close-f"))
    ap.add_argument("--key", required=True)
    ap.add_argument(
        "--items-log",
        required=True,
        help="the items-checked log the closes are appended to (REQUIRED, OI-644: the old default fell back to the "
        "session-128 log)",
    )
    ap.add_argument("--marker-calls", type=int, required=True)
    a = ap.parse_args(argv)
    fn = {"c-list": build_c, "f-list": build_f, "close-f": close_f}[a.cmd]
    try:
        res = fn(Path(a.key), Path(a.items_log), marker_calls=a.marker_calls)
    except (vc.V608Refused, ValueError) as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 3
    print(json.dumps(res, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
