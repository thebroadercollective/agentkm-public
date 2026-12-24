#!/usr/bin/env python3
"""FA-25 — the Fable-Farsi labelling pilot's scorer (lane fa-cards, session 142). Labels in, a verdict out; no text.

The pilot asks ONE question: can Fable lanes label Persian reliably enough to be the TC-FA-6 silver labellers and to
adjudicate fa entity pairs? Two item types, scored separately (the zh B4 precedent,
docs/plans/evolution-2/e9-zh-first-class-plan.md):

  entity   does name A denote the same entity as name B?          labels  same | different
  claim    does this fact row say what the passage says?          labels  confirm | reject

Per type, two blind lanes label every item; a third blind lane labels the items the first two disagree on; the lane
label of an item is the 2-of-3 majority, and an item with no majority is UNDECIDED and counts against agreement.
The lane label is compared with the REFERENCE label (constructed truth, or the Opus 2-of-3 gold of the FA-GOLD packs).

A CALIBRATION lane per type (role "calibration": another model family, the Opus labeller type) labels the same items.
It is never a vote. It is scored ALONE against the reference: below 0.90 the ITEM SET is flawed (the reference or the
task is wrong) and the pilot is NO READING and is rebuilt — never a verdict about Fable (fold r1, review finding 12a).
A reference row whose gold is a Fable adjudication (``gold_basis`` = ``fable_adjudicated``) refuses: a Fable pilot is
not scored against a Fable ruling (finding 12b).

Bars (pre-registered in docs/plans/session-142/farsi/PILOT-FA-25.md before any lane runs):
  raw agreement >= 0.90 on the entity items AND on the claim items; Cohen's kappa >= 0.80 on each;
  canary catch >= 5/6 in EVERY lane; at least 100 scored items per type.
Verdict, in this order:
  NO READING  a lane has not labelled an item it was given; a type has fewer than 100 items; a type has no
              calibration lane, or its calibration lane agrees with the reference on fewer than 0.90 of the items;
              or a lane misses its canaries on its FIRST attempt (that lane is re-dispatched once)
  FAIL        a lane misses its canaries on its SECOND attempt; or a bar is missed on either type
  PASS        otherwise
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

RULE_ID = "fa-25-r3"  # r3: r2 items dealt across classes before the shards are cut
AGREEMENT_BAR = 0.90
#: The calibration lane's own floor against the reference: below it the item set is rebuilt.
CALIBRATION_BAR = 0.90
#: A reference label made by a Fable adjudication can not be the truth a Fable pilot is scored against.
FORBIDDEN_BASIS = "fable_adjudicated"
KAPPA_BAR = 0.80
CANARY_BAR = 5 / 6
MIN_ITEMS = 100
LABELS: dict[str, tuple[str, str]] = {
    "entity": ("same", "different"),
    "claim": ("confirm", "reject"),
}
#: A lane may abstain. An abstention is a legal label that never equals a reference label.
ABSTAIN = "unsure"


def norm_label(s: str) -> str:
    return " ".join(str(s).split()).lower()


def majority(labels: list[str]) -> str | None:
    """The label at least two lanes gave; None when there is none."""
    top = Counter(labels).most_common(1)
    return top[0][0] if top and top[0][1] >= 2 else None


def cohen_kappa(pairs: list[tuple[str, str]]) -> float:
    """Cohen's kappa of (lane label, reference label) pairs. 0.0 when chance agreement is 1 (one class only)."""
    n = len(pairs)
    if not n:
        return 0.0
    po = sum(1 for a, b in pairs if a == b) / n
    ca, cb = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    pe = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    return round((po - pe) / (1 - pe), 6) if pe < 1 else 0.0


def _check(typ: str, lane: str, labels: dict[str, str]) -> dict[str, str]:
    out = {}
    for item, lab in labels.items():
        lab = norm_label(lab)
        if lab not in LABELS[typ] and lab != ABSTAIN:
            raise ValueError(
                f"lane {lane}: item {item}: label {lab!r} is not one of {LABELS[typ]} or {ABSTAIN!r}"
            )
        out[item] = lab
    return out


def score_pilot(
    reference: list[dict[str, Any]],
    lanes: dict[str, dict[str, Any]],
    *,
    canary_counts: dict[str, tuple[int, int]] | None = None,
    required_types: tuple[str, ...] = tuple(LABELS),
    require_calibration: bool = True,
) -> dict[str, Any]:
    """The whole FA-25 verdict rule. ``reference`` rows: item_id, type, gold, optional stratum, optional canary.
    ``lanes``: lane id -> {"type", "attempt", "labels": {item_id: label}, optional "role": "full" | "tiebreak" |
    "calibration"}. ``require_calibration`` is True at the pilot; False only where a probe scores existing lane
    outputs that have no calibration lane (it must say so).

    ``canary_counts`` (lane -> (caught, total)): the canary result as the FA-GOLD kit's ``validate`` step counted it
    per lane; when given it REPLACES the in-band canary items. ``required_types``: both types, always, at the pilot;
    one type only where a probe scores existing outputs that hold one type."""
    forbidden = sorted(r["item_id"] for r in reference if r.get("gold_basis") == FORBIDDEN_BASIS)
    if forbidden:
        raise ValueError(
            f"{len(forbidden)} reference item(s) have gold_basis {FORBIDDEN_BASIS!r}: a Fable pilot is not scored "
            "against a Fable ruling (the item rule excludes them)"
        )
    ref = {r["item_id"]: r for r in reference}
    clean = {
        name: {**lane, "labels": _check(lane["type"], name, lane["labels"])}
        for name, lane in sorted(lanes.items())
    }
    canaries: dict[str, dict[str, int]] = {}
    missing: dict[str, int] = {}
    types: dict[str, dict[str, Any]] = {}
    calibration: dict[str, dict[str, Any]] = {}
    no_calibration: list[str] = []
    for typ in required_types:
        items = sorted(i for i, r in ref.items() if r["type"] == typ and not r.get("canary"))
        kan = sorted(i for i, r in ref.items() if r["type"] == typ and r.get("canary"))
        of_type = {n: ln for n, ln in clean.items() if ln["type"] == typ}
        # the calibration lane(s): scored alone, never in the vote, the canaries and the unit check still apply
        calib = {n: ln for n, ln in of_type.items() if ln.get("role") == "calibration"}
        mine = {n: ln for n, ln in of_type.items() if n not in calib}
        for n, ln in calib.items():
            got = [i for i in kan if i in ln["labels"]]
            if got:
                canaries[n] = {
                    "caught": sum(1 for i in got if ln["labels"][i] == norm_label(ref[i]["gold"])),
                    "total": len(got),
                }
            miss = sum(1 for i in items if i not in ln["labels"])
            if miss:
                missing[n] = miss
        if calib:
            name = sorted(calib)[0]
            right = sum(
                1 for i in items if calib[name]["labels"].get(i) == norm_label(ref[i]["gold"])
            )
            calibration[typ] = {
                "lane": name,
                "n": len(items),
                "agreement": round(right / len(items), 6) if items else 0.0,
            }
        else:
            no_calibration.append(typ)

        # a FULL lane labels every item; a tie-break lane only the disagreements. The role is the lane's own
        # "role" field ("full" | "tiebreak") when it carries one, else: full = labelled more than half the items
        def _is_full(ln: dict[str, Any], items: list[str] = items) -> bool:
            role = ln.get("role")
            if role in ("full", "tiebreak"):
                return role == "full"
            return sum(1 for i in items if i in ln["labels"]) > len(items) / 2

        full = sorted(n for n, ln in mine.items() if _is_full(ln))
        for n, ln in mine.items():
            got = [i for i in kan if i in ln["labels"]]
            if got:
                canaries[n] = {
                    "caught": sum(1 for i in got if ln["labels"][i] == norm_label(ref[i]["gold"])),
                    "total": len(got),
                }
        for n in full:
            miss = sum(1 for i in items if i not in mine[n]["labels"])
            if miss:
                missing[n] = miss
        decided: list[tuple[str, str]] = []
        undecided = 0
        third = 0
        by_stratum: dict[str, list[int]] = {}
        for i in items:
            votes = [ln["labels"][i] for ln in mine.values() if i in ln["labels"]]
            lab = majority(votes)
            first_two = [mine[n]["labels"][i] for n in full[:2] if i in mine[n]["labels"]]
            if lab is not None and len(set(first_two)) > 1:
                third += 1
            gold = norm_label(ref[i]["gold"])
            row = by_stratum.setdefault(str(ref[i].get("stratum", "-")), [0, 0])
            row[0] += 1
            if lab is None:
                undecided += 1
                continue
            decided.append((lab, gold))
            row[1] += int(lab == gold)
        n = len(items)
        agree = sum(1 for a, b in decided if a == b)
        types[typ] = {
            "n": n,
            "full_lanes": full,
            "decided": len(decided),
            "undecided": undecided,
            "third_lane_decided": third,
            "agreement": round(agree / n, 6) if n else 0.0,
            # kappa over ALL items: an undecided item enters as its own label, which never equals the reference
            "kappa": cohen_kappa(_with_undecided(items, ref, mine)),
            "confusion": dict(sorted(Counter(f"{a}|{b}" for a, b in decided).items())),
            "by_stratum": {k: {"n": v[0], "agree": v[1]} for k, v in sorted(by_stratum.items())},
        }
    if canary_counts is not None:
        canaries = {n: {"caught": int(c), "total": int(t)} for n, (c, t) in canary_counts.items()}
    out: dict[str, Any] = {
        "rule_id": RULE_ID,
        "types": types,
        "calibration": calibration,
        "canaries": dict(sorted(canaries.items())),
    }

    def _done(verdict: str, reason: str) -> dict[str, Any]:
        return {**out, "verdict": verdict, "reason": reason}

    if missing:
        return _done("NO READING", f"missing units: {dict(sorted(missing.items()))}")
    for typ, t in types.items():
        if t["n"] < MIN_ITEMS or len(t["full_lanes"]) < 2:
            return _done(
                "NO READING",
                f"{typ}: {t['n']} items and {len(t['full_lanes'])} full lanes (need {MIN_ITEMS} and 2)",
            )
    if require_calibration and no_calibration:
        return _done(
            "NO READING", f"{no_calibration}: no calibration lane (role 'calibration') for the type"
        )
    weak = {t: c["agreement"] for t, c in calibration.items() if c["agreement"] < CALIBRATION_BAR}
    if weak:
        return _done(
            "NO READING",
            f"calibration lane below {CALIBRATION_BAR} against the reference on {weak}: the item set is flawed "
            "and is rebuilt; no verdict is read about the piloted lanes",
        )
    bad = sorted(
        n for n, c in canaries.items() if c["total"] == 0 or c["caught"] / c["total"] < CANARY_BAR
    )
    without = sorted(
        n for n, ln in clean.items() if ln["type"] in required_types and n not in canaries
    )
    if without:
        return _done("NO READING", f"lane(s) {without} carry no canary")
    if bad:
        # r2 (G-0 review m3): a CALIBRATION lane's canary miss is never a verdict about the piloted lanes, on any
        # attempt: NO READING (re-dispatch it; a second miss replaces the calibration lane, the pilot is not read)
        calib_bad = [n for n in bad if clean[n].get("role") == "calibration"]
        if calib_bad:
            return _done(
                "NO READING",
                f"calibration lane(s) {calib_bad} miss their canaries (below 5/6): no verdict about the piloted lanes",
            )
        second = [n for n in bad if int(clean[n].get("attempt", 1)) >= 2]
        if second:
            return _done("FAIL", f"lane(s) {second} miss their canaries on the second attempt")
        return _done(
            "NO READING", f"lane(s) {bad} miss their canaries (below 5/6): re-dispatch once"
        )
    failed = []
    for typ, t in types.items():
        if t["agreement"] < AGREEMENT_BAR:
            failed.append(f"{typ} agreement {t['agreement']} below {AGREEMENT_BAR}")
        if t["kappa"] < KAPPA_BAR:
            failed.append(f"{typ} kappa {t['kappa']} below {KAPPA_BAR}")
    if failed:
        return _done("FAIL", "; ".join(failed))
    return _done(
        "PASS",
        "; ".join(
            f"{typ} agreement {t['agreement']} kappa {t['kappa']} on {t['n']}"
            for typ, t in types.items()
        ),
    )


def _with_undecided(items, ref, mine) -> list[tuple[str, str]]:
    """(lane label, reference) for every item, an undecided item entering as the label 'undecided'."""
    pairs = []
    for i in items:
        lab = majority([ln["labels"][i] for ln in mine.values() if i in ln["labels"]])
        pairs.append((lab or "undecided", norm_label(ref[i]["gold"])))
    return pairs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--reference", type=Path, required=True, help="JSONL: item_id, type, gold, stratum, canary"
    )
    ap.add_argument(
        "--lanes", type=Path, required=True, help="JSON: {lane: {type, attempt, labels}}"
    )
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    reference = [json.loads(ln) for ln in a.reference.read_text("utf-8").splitlines() if ln.strip()]
    out = score_pilot(reference, json.loads(a.lanes.read_text("utf-8")))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"FA-25 VERDICT {out['verdict']}: {out['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
