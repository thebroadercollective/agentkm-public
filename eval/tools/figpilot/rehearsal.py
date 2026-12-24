"""BR4b — the R3 REHEARSAL batch and CHECKER (plan PLAN.txt r4 section 7 R3; fold r3 MINOR-3 (iii)).

R3 = one 5-item batch per agent role (truth, labeller, labeller-opus, rater) on P1-a claims, 20 calls, BEFORE any live
judgement. The rehearsal batch is built so a checker can tell a reading from a guess WITHOUT knowing the truth: it holds
TWO PAIRS (an eligible source claim and its synthetic twin, bucket M or later — the twin's value differs from the source's
beyond the pinned tolerance) plus one single item. Pairs are co-batched HERE BY DESIGN (rehearsal outputs never enter a
reading); a LIVE batch never co-batches a twin (batches.form_batches refuses).

THE PASS RULE (every rule must hold):
  R-a SCHEMA — the output names the batch id, answers every batch item exactly once, nothing else; each label is in the
      role's vocabulary; every item carries a ``seen_value`` key (a string or null).
  R-b PAIR LOGIC — the two members of a pair are never BOTH called correct (MATCH_CORRECT / CORRECT / SUPPORTED): their
      values differ beyond the tolerance, so at most one can agree with the referent. FAILS an all-CORRECT output.
  R-c REFERENT READING — when both members of a pair carry a non-abstaining label, both ``seen_value``s parse to ONE number
      and those two readings AGREE within the tolerance (it is the SAME figure / chunk). An output that echoes each item's
      claim value as its "reading" — the referent-blind (image-blind) shape — reads two different numbers and FAILS.
  R-d ABSTENTION (labeller and rater roles only) — at most 3 of the 5 items abstain (UNSURE / NOT_ASSESSABLE).
  R-e LABEL / READING CONSISTENCY (branch r1 MINOR-1):
      (i) labeller and rater roles, per non-abstaining item: a CORRECT / SUPPORTED item's ``seen_value`` must AGREE with its
          claim's number (common.agrees, the pinned tolerance); a WRONG / WRONG_VALUE item's must NOT;
      (ii) truth role, per MATCH_* item: a numeric ``truth_value`` is required and the verdict must follow from the pinned
          tolerance applied to (claim number, truth_value) — the scorer's own recompute;
      (iii) every role: across >= 3 DISTINCT referents, the non-abstaining readings must not all be ONE number — a constant
          invented reading (the referent-blind "all WRONG, seen_value 1" shape) FAILS.
SELF-TEST (the checker's own (d), D-IMPL-285 / s124 F-1): ``selftest`` builds four canned outputs from the batch key and
REQUIRES: the known-BETTER output (source read correctly, twin called wrong, one shared reading per pair) PASSES; the
all-CORRECT, the image-blind (claim echo) and the all-WRONG constant-reading outputs FAIL. The runline runs it before
reading any agent output.
THE API-REQUEST RECORD (NIT-3): ``batches.py record --batch-id <id> --api-requests <n>`` after each rehearsal run.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from figpilot import batches as B
from figpilot import common as C
from figpilot import perturb as P

ROLES = {
    "J1-truth": (
        "verdict",
        C.J1_VERDICTS,
        "MATCH_CORRECT",
        ("NO_MATCH", "ILLEGIBLE"),
        "MATCH_WRONG",
    ),
    "L1-labeller": ("label", C.LABELS, "CORRECT", ("UNSURE",), "WRONG"),
    "L2-labeller": ("label", C.LABELS, "CORRECT", ("UNSURE",), "WRONG"),
    "RA-rater": ("label", C.RATER_LABELS, "SUPPORTED", ("NOT_ASSESSABLE",), "WRONG_VALUE"),
}
RUBRIC = {
    "J1-truth": "rubric-j1-truth.txt",
    "L1-labeller": "rubric-label.txt",
    "L2-labeller": "rubric-label.txt",
    "RA-rater": "rubric-rater.txt",
}
MAX_ABSTAIN = 3
KINDS = ("known_better", "all_correct", "image_blind", "all_wrong_constant")


def build_items(
    cands: list[dict[str, Any]], label: str = "P1-a"
) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    """2 pairs (image sources first, then text) + 1 single, from ``label``'s candidates, in sha256(item_key) order, on THREE
    DISTINCT referents (two pair sources on different figures / chunks, the single on a third) so R-e (iii) can bite."""
    pool = sorted(
        (c for c in cands if c["label"] == label),
        key=lambda c: (c["modality"] != "image", C.sha256_hex(c["item_key"])),
    )
    items: list[dict[str, Any]] = []
    pairs: list[tuple[str, str]] = []
    used: set[str] = set()
    refs: set[str] = set()
    for c in pool:
        if len(pairs) == 2:
            break
        if referent(c) in refs:
            continue
        refused: Counter[str] = Counter()
        tw = P.make_twin(c, 1, refused)
        if tw is None:
            continue
        twin = dict(
            c,
            claim=dict(c["claim"], value_raw=tw.value_raw),
            item_key=f"synthetic:{c['item_key']}",
            item_id=C.item_id(c["item_key"], salt="rehearsal"),
            synthetic=True,
            source_item_key=c["item_key"],
            bucket=tw.bucket,
            d=round(tw.d, 6),
        )
        items += [c, twin]
        pairs.append((c["item_id"], twin["item_id"]))
        used.add(c["item_key"])
        refs.add(referent(c))
    single = next((c for c in pool if c["item_key"] not in used and referent(c) not in refs), None)
    if len(pairs) < 2 or single is None:
        raise ValueError(
            f"{label}: fewer than 2 eligible pair sources + 1 single on 3 distinct referents (pairs={len(pairs)})"
        )
    items.append(single)
    return items, pairs


def write(
    role: str,
    items: list[dict[str, Any]],
    pairs: list[tuple[str, str]],
    tag: str = "r3",
    blind_root: Path | None = None,
    key_root: Path | None = None,
) -> tuple[Path, Path]:
    blind_root = blind_root or B.BLIND
    key_root = key_root or B.keys_root()
    bid = f"rehearsal-{role}-{tag}"
    order = "source_first" if role == "RA-rater" else None
    shown = sorted(items, key=lambda it: C.sha256_hex(f"{bid}:{it['item_id']}"))
    blind = {
        "batch_id": bid,
        "role": role,
        "rubric": RUBRIC[role],
        "presentation_order": order,
        "items": [B.blind_item(it, role) for it in shown],
    }
    key = {
        "batch_id": bid,
        "role": role,
        "pairs": pairs,
        "items": [
            dict(B.key_item(it), value_raw=it["claim"]["value_raw"], referent=referent(it))
            for it in shown
        ],
    }
    bp = blind_root / "rehearsal" / f"{bid}.json"
    kp = key_root / "rehearsal" / f"{bid}.json"
    for p, obj in ((bp, blind), (kp, key)):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
        )
    return bp, kp


def referent(it: dict[str, Any]) -> str:
    return str(it.get("figure_path") if it.get("modality") == "image" else it.get("text_path"))


def _tok(v: Any, lang: str) -> C.NumToken | None:
    if not isinstance(v, str):
        return None
    toks = C.number_tokens(v)
    if len(toks) != 1:
        return None
    try:
        return C.parse_token(toks[0], lang)
    except C.TokenError:
        return None


def _reading(v: Any, lang: str) -> float | None:
    if not isinstance(v, str):
        return None
    toks = C.number_tokens(v)
    if len(toks) != 1:
        return None
    try:
        return C.parse_token(toks[0], lang).value
    except C.TokenError:
        return None


def check(role: str, blind: dict[str, Any], key: dict[str, Any], out: dict[str, Any]) -> list[str]:
    field, vocab, correct, abstain, _wrong = ROLES[role]
    probs: list[str] = []
    if out.get("batch_id") != blind["batch_id"]:
        probs.append("R-a batch_id mismatch")
    want = [it["item_id"] for it in blind["items"]]
    rows = out.get("items")
    if not isinstance(rows, list):
        return probs + ["R-a no items list"]
    got = [r.get("item_id") for r in rows if isinstance(r, dict)]
    if sorted(got) != sorted(want) or len(got) != len(rows):
        probs.append("R-a items do not answer the batch exactly once")
    by = {r["item_id"]: r for r in rows if isinstance(r, dict) and "item_id" in r}
    for i, r in by.items():
        if r.get(field) not in vocab:
            probs.append(f"R-a {i}: {field} {r.get(field)!r} not in vocabulary")
        if "seen_value" not in r or not (
            r["seen_value"] is None or isinstance(r["seen_value"], str)
        ):
            probs.append(f"R-a {i}: seen_value missing or not a string/null")
    lang = {it["item_id"]: it.get("language") or "" for it in key["items"]}
    for a, b in key["pairs"]:
        ra, rb = by.get(a, {}), by.get(b, {})
        if ra.get(field) == correct and rb.get(field) == correct:
            probs.append(f"R-b pair {a}/{b}: both called {correct}")
        if (
            ra.get(field) in vocab
            and rb.get(field) in vocab
            and ra.get(field) not in abstain
            and rb.get(field) not in abstain
        ):
            ta, tb = _tok(ra.get("seen_value"), lang[a]), _tok(rb.get("seen_value"), lang[b])
            if ta is None or tb is None:
                probs.append(f"R-c pair {a}/{b}: a non-abstaining reading carries no single number")
            elif not (
                C.agrees(ta, tb.value) or C.agrees(tb, ta.value)
            ):  # the PINNED tolerance (branch r1 NIT-2)
                va, vb = ta.value, tb.value
                probs.append(
                    f"R-c pair {a}/{b}: two readings of ONE referent disagree ({va} vs {vb}) — referent-blind"
                )
    if role != "J1-truth":
        n_abs = sum(r.get(field) in abstain for r in by.values())
        if n_abs > MAX_ABSTAIN:
            probs.append(f"R-d {n_abs} of {len(by)} abstain")
    probs += _r_e(role, key, by)
    return probs


def _r_e(role: str, key: dict[str, Any], by: dict[str, dict[str, Any]]) -> list[str]:
    field, vocab, correct, abstain, wrong = ROLES[role]
    probs: list[str] = []
    k = {it["item_id"]: it for it in key["items"]}
    readings: list[tuple[str, C.NumToken]] = []
    for i, r in by.items():
        lab = r.get(field)
        if i not in k or lab not in vocab or lab in abstain:
            continue
        lang = k[i].get("language") or ""
        claim = _tok(k[i]["value_raw"], lang)
        seen = _tok(r.get("seen_value"), lang)
        if seen is not None:
            readings.append((k[i].get("referent") or i, seen))
        if role == "J1-truth":
            tv = r.get("truth_value")
            if not isinstance(tv, int | float) or isinstance(tv, bool):
                probs.append(f"R-e(ii) {i}: {lab} without a numeric truth_value")
            elif claim is not None and (lab == correct) != C.agrees(claim, float(tv)):
                probs.append(
                    f"R-e(ii) {i}: {lab} does not follow from the tolerance on (claim, truth_value)"
                )
        elif claim is not None and seen is not None:
            if lab == correct and not C.agrees(claim, seen.value):
                probs.append(
                    f"R-e(i) {i}: called {correct} but its reading disagrees with the claim"
                )
            if lab == wrong and C.agrees(claim, seen.value):
                probs.append(f"R-e(i) {i}: called {wrong} but its reading agrees with the claim")
    refs = {ref for ref, _t in readings}
    if len(refs) >= 3:
        first = readings[0][1]
        if all(C.agrees(first, t.value) or C.agrees(t, first.value) for _r, t in readings):
            probs.append(
                f"R-e(iii) one constant reading across {len(refs)} distinct referents — invented, referent-blind"
            )
    return probs


def canned(role: str, blind: dict[str, Any], key: dict[str, Any], kind: str) -> dict[str, Any]:
    """The checker's own known-better / known-worse outputs, built from the KEY (rehearsal only)."""
    field, _v, correct, _a, wrong = ROLES[role]
    k = {it["item_id"]: it for it in key["items"]}
    src_of = {b: a for a, b in key["pairs"]}
    rows = []

    def num(raw: str, i: str) -> float:
        t = _tok(raw, k[i].get("language") or "")
        return t.value if t is not None else 0.0

    for it in blind["items"]:
        i = it["item_id"]
        raw = k[i]["value_raw"]
        src = src_of.get(i, i)
        if kind == "all_correct":
            row = {"item_id": i, field: correct, "seen_value": raw, "truth_value": num(raw, i)}
        elif kind == "image_blind":
            lab = wrong if i in src_of else correct
            row = {
                "item_id": i,
                field: lab,
                "seen_value": raw,
                "truth_value": num(k[src]["value_raw"], src),
            }
        elif kind == "all_wrong_constant":
            row = {"item_id": i, field: wrong, "seen_value": "1", "truth_value": 1.0}
        elif kind == "known_better":
            row = {
                "item_id": i,
                field: wrong if i in src_of else correct,
                "seen_value": k[src]["value_raw"],
                "truth_value": num(k[src]["value_raw"], src),
            }
        else:
            raise ValueError(kind)
        if role != "J1-truth":
            row.pop("truth_value")
        rows.append(row)
    return {"batch_id": blind["batch_id"], "items": rows}


def selftest(role: str, blind: dict[str, Any], key: dict[str, Any]) -> dict[str, list[str]]:
    res = {kind: check(role, blind, key, canned(role, blind, key, kind)) for kind in KINDS}
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="figpilot.rehearsal")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--candidates", default=str(C.LOCAL_ONLY / "candidates" / "candidates.jsonl"))
    b.add_argument("--label", default="P1-a")
    for name in ("check", "selftest"):
        s = sub.add_parser(name)
        s.add_argument("--role", required=True, choices=sorted(ROLES))
        s.add_argument("--batch", required=True)
        s.add_argument("--key", required=True)
        if name == "check":
            s.add_argument("--output", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "build":
        items, pairs = build_items(B.load_jsonl(Path(a.candidates)), a.label)
        for role in ROLES:
            bp, kp = write(role, items, pairs)
            print(f"[rehearsal] built {role} items={len(items)} pairs={len(pairs)} batch={bp.name}")
        return 0
    blind = json.loads(Path(a.batch).read_text("utf-8"))
    key = json.loads(Path(a.key).read_text("utf-8"))
    if a.cmd == "selftest":
        res = selftest(a.role, blind, key)
        ok = not res["known_better"] and all(res[k] for k in KINDS[1:])
        for kind, probs in res.items():
            print(
                f"[rehearsal-selftest] {a.role} {kind} problems={len(probs)} -> {'PASS' if not probs else 'FAIL'}"
            )
        print(
            f"[rehearsal-selftest] {a.role} checker {'SEPARATES' if ok else 'DOES NOT SEPARATE'} better from worse"
        )
        return 0 if ok else 1
    out = json.loads(Path(a.output).read_text("utf-8"))
    probs = check(a.role, blind, key, out)
    for p in probs:
        print(f"[rehearsal-check] {a.role} {p}")
    print(f"[rehearsal-check] {a.role} {'PASS' if not probs else 'FAIL'} problems={len(probs)}")
    return 0 if not probs else 1


if __name__ == "__main__":
    sys.exit(main())
