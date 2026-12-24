"""BR4 — the SCORER and the set builders that sit between the judgement legs (plan PLAN.txt r4 sections 4, 8 and 9).
Report-only (R-127-8): no verdict, no gate row, no lever. Every SYNTHETIC reading is labelled ``SYNTHETIC(report-only)``.

  j1      J1 outputs -> ``local-only/j1-final.jsonl``: the reader's verdict, and the FINAL verdict RECOMPUTED by the pinned
          tolerance (``common.agrees``) whenever the reader matched a published value (a non-model mechanism decides
          MATCH_CORRECT vs MATCH_WRONG; the reader's own call is kept beside it and their disagreement counted).
  j2      the J2 check batches: EVERY final MATCH_WRONG + up to KC_INTO_C MATCH_CORRECT per modality (systematic by
          sha256(item_key)) — every known-correct item that can enter C (fold r2 MINOR-1).
  set-c   J2 outputs -> C = Fable-confirmed natural known-wrong + SYNTHETIC twins (perturb.build over the confirmed
          known-correct, n = min(20 - KW, KC)) + the confirmed known-correct; ``local-only/C.jsonl``.
  rc      the rater-C batches: the items whose 3-class A/B readings disagree.
  report  the section-9 report lines, counts only, BY KEY.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from figpilot import batches as B
from figpilot import common as C
from figpilot import perturb as P

OUT = C.LOCAL_ONLY / "out"  # agents' outputs: out/<role>/<batch_id>.json


# ---- statistics ---------------------------------------------------------------------------------------------------------
def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (math.nan, math.nan)
    p = k / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(0.0, mid - half), min(1.0, mid + half))


def rate(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    if n == 0:
        return "k=0 n=0 rate=NA ci95=NA"
    return f"k={k} n={n} rate={k / n:.3f} ci95=[{lo:.3f},{hi:.3f}]"


def rel_bucket(rel: float) -> str:
    if rel < 0.03:
        return "lt0.03"
    for name, lo, hi in P.BUCKETS:
        if lo <= rel < hi or (name == "L" and rel == hi):
            return name
    return "gt1.00"


# ---- J1 ----------------------------------------------------------------------------------------------------------------
def j1_final(
    cands: list[dict[str, Any]], outs: dict[str, dict[str, Any]]
) -> tuple[list[dict[str, Any]], Counter[str]]:
    cnt: Counter[str] = Counter()
    res: list[dict[str, Any]] = []
    for c in cands:
        o = outs.get(c["item_id"])
        if o is None:
            cnt["unanswered"] += 1
            continue
        v = o.get("verdict")
        if v not in C.J1_VERDICTS:
            raise ValueError(f"J1 {c['item_id']}: verdict {v!r} not in {C.J1_VERDICTS}")
        final, rel = v, None
        tv = o.get("truth_value")
        if (
            v in ("MATCH_CORRECT", "MATCH_WRONG")
            and isinstance(tv, int | float)
            and not isinstance(tv, bool)
        ):
            reason, tok = P.exclusion(c)
            toks = C.number_tokens(c["claim"].get("value_raw") or "")
            if tok is None and len(toks) == 1:
                try:
                    tok = C.parse_token(toks[0], c.get("language") or "")
                except C.TokenError:
                    tok = None
            if tok is not None:
                final = "MATCH_CORRECT" if C.agrees(tok, float(tv)) else "MATCH_WRONG"
                rel = abs(tok.value - float(tv)) / abs(float(tv)) if tv else None
                cnt["recomputed"] += 1
                cnt["reader_vs_tolerance_disagree"] += final != v
            else:
                cnt[f"kept_reader_verdict_{reason or 'token'}"] += 1
        cnt[f"{c['modality']}:{final}"] += 1
        res.append(
            dict(
                c,
                j1_reader=v,
                j1_final=final,
                truth_value=tv,
                rel_err=rel,
                data_ref=o.get("data_ref"),
            )
        )
    return res, cnt


# ---- set builders ----------------------------------------------------------------------------------------------------
def j2_items(j1: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for mod in ("image", "text"):
        m = [r for r in j1 if r["modality"] == mod]
        out += [r for r in m if r["j1_final"] == "MATCH_WRONG"]
        out += B.systematic([r for r in m if r["j1_final"] == "MATCH_CORRECT"], B.KC_INTO_C)
    return out


def set_c(
    j1: list[dict[str, Any]], j2_outs: dict[str, dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    c_set: list[dict[str, Any]] = []
    info: dict[str, Any] = {}
    for mod in ("image", "text"):
        kw, kc, disputed = [], [], Counter()
        for r in j1:
            if r["modality"] != mod or r["item_id"] not in j2_outs:
                continue
            v = j2_outs[r["item_id"]].get("verdict")
            if v not in C.J2_VERDICTS:
                raise ValueError(f"J2 {r['item_id']}: verdict {v!r} not in {C.J2_VERDICTS}")
            if v != "CONFIRM":
                disputed[f"{r['j1_final']}:{v}"] += 1
                continue
            (kw if r["j1_final"] == "MATCH_WRONG" else kc).append(r)
        n_syn = P.n_synthetic(len(kw), len(kc))
        twins, tcounts = P.build(kc, n_syn)
        for r in kw:
            c_set.append(dict(r, truth="WRONG"))
        for r in twins:
            c_set.append(dict(r, truth="WRONG"))
        for r in kc:
            c_set.append(dict(r, truth="CORRECT"))
        se = math.sqrt(0.8 * 0.2 / len(twins)) if twins else math.nan
        info[mod] = {
            "KW_natural": len(kw),
            "KC_confirmed": len(kc),
            "synthetic": len(twins),
            "SE_synthetic_at_s0.8": round(se, 3) if twins else "NA",
            "j2_not_confirmed": dict(sorted(disputed.items())),
            "twin_rule": tcounts,
            "source_exclusion_census": P.exclusion_census(kc),
        }
    return c_set, info


def three_class(label: str) -> str:
    return C.RATER_3CLASS[label]


def rater_final(a: str | None, b: str | None, c: str | None) -> str:
    votes = [three_class(x) for x in (a, b, c) if x is not None]
    if a is not None and b is not None and three_class(a) == three_class(b):
        return three_class(a)
    cnt = Counter(votes)
    top, n = cnt.most_common(1)[0] if cnt else ("NA", 0)
    return top if n >= 2 else "NA"


def rc_items(
    c_set: list[dict[str, Any]], ra: dict[str, dict[str, Any]], rb: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    out = []
    for it in c_set:
        a, b = ra.get(it["item_id"]), rb.get(it["item_id"])
        if a and b and three_class(a["label"]) != three_class(b["label"]):
            out.append(it)
    return out


def validated(role: str, outs: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    vocab = C.LABELS if role.startswith("L") else C.RATER_LABELS
    for i, o in outs.items():
        if o.get("label") not in vocab:
            raise ValueError(f"{role} {i}: label {o.get('label')!r} not in {vocab}")
    return outs


# ---- the report --------------------------------------------------------------------------------------------------------
def _cls(it: dict[str, Any]) -> str:
    if it["truth"] == "CORRECT":
        return "KC"
    return "KW_synthetic" if it.get("synthetic") else "KW_natural"


def report(
    cands: list[dict[str, Any]],
    j1: list[dict[str, Any]],
    j2_outs: dict[str, dict[str, Any]],
    c_set: list[dict[str, Any]],
    outs: dict[str, dict[str, dict[str, Any]]],
    dispatch_rows: list[dict[str, str]],
) -> list[str]:
    L: list[str] = []
    # (1) yield
    for mod in ("image", "text"):
        m = [r for r in j1 if r["modality"] == mod]
        vc = Counter(r["j1_final"] for r in m)
        L.append(
            f"yield {mod} items={sum(c['modality'] == mod for c in cands)} read={len(m)} "
            + " ".join(f"{v}={vc.get(v, 0)}" for v in C.J1_VERDICTS)
        )
        for dim in ("page_class", "language", "label"):
            by = Counter(f"{r.get(dim)}:{r['j1_final']}" for r in m)
            L.append(f"yield {mod} by_{dim} " + " ".join(f"{k}={v}" for k, v in sorted(by.items())))
        rb = Counter(
            rel_bucket(r["rel_err"])
            for r in m
            if r["j1_final"] == "MATCH_WRONG" and r["rel_err"] is not None
        )
        L.append(
            f"natural MATCH_WRONG rel_err buckets {mod} "
            + " ".join(f"{k}={v}" for k, v in sorted(rb.items()))
        )
    # truth reader vs Fable
    conf = Counter(
        f"{r['modality']}:{r['j1_final']}:{j2_outs[r['item_id']]['verdict']}"
        for r in j1
        if r["item_id"] in j2_outs
    )
    L.append("truth_vs_fable " + " ".join(f"{k}={v}" for k, v in sorted(conf.items())))
    # (2) labellers
    for mod in ("image", "text"):
        for cls in ("KW_natural", "KW_synthetic", "KC"):
            its = [it for it in c_set if it["modality"] == mod and _cls(it) == cls]
            tag = "SYNTHETIC(report-only) " if cls == "KW_synthetic" else ""
            for role in ("L1-labeller", "L2-labeller"):
                o = outs.get(role, {})
                lab = [o[it["item_id"]]["label"] for it in its if it["item_id"] in o]
                what = "sensitivity" if cls.startswith("KW") else "false_alarm"
                L.append(
                    f"{tag}labeller {role} {mod} {cls} {what} {rate(sum(x == 'WRONG' for x in lab), len(lab))} unsure={sum(x == 'UNSURE' for x in lab)}"
                    f" answered={len(lab)} unanswered={len(its) - len(lab)}"
                )
            l1, l2 = outs.get("L1-labeller", {}), outs.get("L2-labeller", {})
            both = [
                (l1[i["item_id"]]["label"], l2[i["item_id"]]["label"])
                for i in its
                if i["item_id"] in l1 and i["item_id"] in l2
            ]
            L.append(
                f"{tag}labeller joint {mod} {cls} both_WRONG {rate(sum(a == b == 'WRONG' for a, b in both), len(both))}"
                f" | both_CORRECT {rate(sum(a == b == 'CORRECT' for a, b in both), len(both))}"
            )
            if cls == "KW_synthetic":
                for name, _lo, _hi in P.BUCKETS:
                    bi = [it for it in its if it.get("bucket") == name]
                    for role in ("L1-labeller", "L2-labeller"):
                        o = outs.get(role, {})
                        k = sum(
                            o[i["item_id"]]["label"] == "WRONG" for i in bi if i["item_id"] in o
                        )
                        L.append(
                            f"SYNTHETIC(report-only) labeller {role} {mod} bucket {name} WRONG={k} of n={len(bi)} (counts, no rate)"
                        )
    # raters: final 3-class, s and f as a PAIR (r3 NIT-1: they share referents — correlated, never independent evidence)
    ra, rb, rc = outs.get("RA-rater", {}), outs.get("RB-rater", {}), outs.get("RC-rater", {})
    final: dict[str, str] = {}
    for it in c_set:
        i = it["item_id"]
        a = ra.get(i, {}).get("label")
        b = rb.get(i, {}).get("label")
        c = rc.get(i, {}).get("label")
        if a is not None and b is not None:
            final[i] = rater_final(a, b, c)
    # branch r1 MINOR-4: every rate's population is printed — an UNANSWERED item never leaves a denominator silently
    for role, pool in (
        ("RA-rater", c_set),
        ("RB-rater", c_set),
        (
            "RC-rater",
            [
                it
                for it in c_set
                if it["item_id"] in ra
                and it["item_id"] in rb
                and three_class(ra[it["item_id"]]["label"])
                != three_class(rb[it["item_id"]]["label"])
            ],
        ),
    ):
        o = outs.get(role, {})
        for mod in ("image", "text"):
            mp = [it for it in pool if it["modality"] == mod]
            n_ans = sum(it["item_id"] in o for it in mp)
            L.append(
                f"answered {role} {mod} assigned={len(mp)} answered={n_ans} unanswered={len(mp) - n_ans}"
            )
    for mod in ("image", "text"):
        for kw_cls in ("KW_natural", "KW_synthetic"):
            n_cls = sum(1 for it in c_set if it["modality"] == mod and _cls(it) == kw_cls)
            n_kc = sum(1 for it in c_set if it["modality"] == mod and _cls(it) == "KC")
            kw = [
                it
                for it in c_set
                if it["modality"] == mod and _cls(it) == kw_cls and it["item_id"] in final
            ]
            kc = [
                it
                for it in c_set
                if it["modality"] == mod and _cls(it) == "KC" and it["item_id"] in final
            ]
            tag = "SYNTHETIC(report-only) " if kw_cls == "KW_synthetic" else ""
            L.append(
                f"{tag}rater_pair final {mod} {kw_cls}: s {rate(sum(final[i['item_id']] == 'ERROR' for i in kw), len(kw))}"
                f" || f(KC) {rate(sum(final[i['item_id']] == 'ERROR' for i in kc), len(kc))}"
                f" NA={sum(final[i['item_id']] == 'NA' for i in kw + kc)}"
                f" final_read KW={len(kw)} of {n_cls} KC={len(kc)} of {n_kc}"
            )
            if kw_cls == "KW_synthetic":
                f_line = rate(sum(final[i["item_id"]] == "ERROR" for i in kc), len(kc))
                for name, _lo, _hi in P.BUCKETS:
                    bi = [
                        it
                        for it in c_set
                        if it["modality"] == mod and _cls(it) == kw_cls and it.get("bucket") == name
                    ]
                    bf = [it for it in bi if it["item_id"] in final]
                    L.append(
                        f"SYNTHETIC(report-only) rater_pair final {mod} bucket {name}: s"
                        f" {rate(sum(final[i['item_id']] == 'ERROR' for i in bf), len(bf))} || f(KC) {f_line}"
                        f" answered={len(bf)} unanswered={len(bi) - len(bf)} (counts; n is small)"
                    )
        # R3: sensitivity on the known-wrong items BOTH labellers call WRONG vs on ALL natural known-wrong items
        l1, l2 = outs.get("L1-labeller", {}), outs.get("L2-labeller", {})
        nat = [
            it
            for it in c_set
            if it["modality"] == mod and _cls(it) == "KW_natural" and it["item_id"] in final
        ]
        agreed = [
            it
            for it in nat
            if l1.get(it["item_id"], {}).get("label")
            == "WRONG"
            == l2.get(it["item_id"], {}).get("label")
        ]
        k_all = sum(final[i["item_id"]] == "ERROR" for i in nat)
        k_ag = sum(final[i["item_id"]] == "ERROR" for i in agreed)
        readable = len(nat) >= 5 and len(agreed) >= 1
        L.append(
            f"R3 {mod} natural: s_both_labellers_wrong {rate(k_ag, len(agreed))} | s_all_known_wrong {rate(k_all, len(nat))} readable={readable}"
        )
    # (3) calls by key
    items = sum(int(r["items_checked"]) for r in dispatch_rows)
    reqs = sum(int(r["api_requests"]) for r in dispatch_rows if r["api_requests"].isdigit())
    pending = sum(not r["api_requests"].isdigit() for r in dispatch_rows)
    L.append(f"calls_items_checked={items}")
    L.append(f"agent_api_requests={reqs} (information only; pending_rows={pending})")
    by_role = Counter()
    for r in dispatch_rows:
        by_role[r["role"]] += int(r["items_checked"])
    L.append(
        "calls_items_checked_by_role " + " ".join(f"{k}={v}" for k, v in sorted(by_role.items()))
    )
    return L


# ---- CLI --------------------------------------------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="figpilot.score")
    ap.add_argument("cmd", choices=("j1", "j2", "check-j2", "set-c", "rc", "report"))
    ap.add_argument("--candidates", default=str(C.LOCAL_ONLY / "candidates" / "candidates.jsonl"))
    ap.add_argument("--out-root", default=str(OUT))
    ap.add_argument("--data-map", default=str(C.LOCAL_ONLY / "data-map.json"))
    ap.add_argument("--tag", default="live")
    ap.add_argument("--dispatch-log", default=str(C.DISPATCH_LOG))
    a = ap.parse_args(argv)
    out_root = Path(a.out_root)
    j1_path = C.LOCAL_ONLY / "j1-final.jsonl"
    c_path = C.LOCAL_ONLY / "C.jsonl"
    cands = B.load_jsonl(Path(a.candidates))
    if a.cmd == "j1":
        res, cnt = j1_final(cands, B.load_outputs(out_root / "J1-truth"))
        with open(j1_path, "w", encoding="utf-8") as fh:
            for r in res:
                fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True, default=str) + "\n")
        print(
            "[score-j1] "
            + " ".join(f"{k}={v}" for k, v in sorted(cnt.items()))
            + f" sha256={C.sha256_file(j1_path)}"
        )
        return 0
    j1 = B.load_jsonl(j1_path)
    dmap = json.loads(Path(a.data_map).read_text("utf-8")) if Path(a.data_map).exists() else {}
    if a.cmd == "j2":
        its = j2_items(j1)
        extra = {
            r["item_id"]: {
                "data_csvs": dmap.get(f"{r['label']}:{r['cut_page']}", []),
                "j1": {
                    "verdict": r["j1_final"],
                    "truth_value": r["truth_value"],
                    "data_ref": r.get("data_ref"),
                },
            }
            for r in its
        }
        n = 0
        for mod, m in B.by_modality(its).items():
            n += len(
                B.write_batches(
                    "J2-check",
                    B.form_batches(m, B.BATCH_SIZE["J2-check"]),
                    rubric="rubric-j2-check.txt",
                    tag=f"{a.tag}-{mod}",
                    extra=extra,
                )
            )
        print(
            f"[score-j2] items={len(its)} batches={n} "
            + " ".join(
                f"{k}={v}"
                for k, v in sorted(Counter(f"{r['modality']}:{r['j1_final']}" for r in its).items())
            )
        )
        return 0
    j2 = B.load_outputs(out_root / "J2-check")
    if a.cmd == "check-j2":
        # branch r1 MINOR-5: the FIRST-LIVE-BATCH checkpoint for J2 (unrehearsed): every answered row in vocabulary, the
        # dispatched batches' items answered — read BEFORE the next J2 batch is dispatched.
        bad = [i for i, o in j2.items() if o.get("verdict") not in C.J2_VERDICTS]
        dispatched = {f.stem for f in (out_root / "J2-check").glob("*.json")}
        assigned = []
        for f in sorted((B.BLIND / "J2-check").glob("*.json")):
            if f.stem in dispatched:
                assigned += [it["item_id"] for it in json.loads(f.read_text("utf-8"))["items"]]
        missing = [i for i in assigned if i not in j2]
        vc = Counter(o.get("verdict") for o in j2.values())
        print(
            f"[score-check-j2] batches={len(dispatched)} assigned={len(assigned)} answered={len(assigned) - len(missing)}"
            f" unanswered={len(missing)} out_of_vocabulary={len(bad)} "
            + " ".join(f"{k}={v}" for k, v in sorted(vc.items()))
        )
        return 0 if not bad and not missing else 1
    if a.cmd == "set-c":
        c_set, info = set_c(j1, j2)
        with open(c_path, "w", encoding="utf-8") as fh:
            for r in c_set:
                fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True, default=str) + "\n")
        for mod, d in info.items():
            print(
                f"[score-set-c] SYNTHETIC(report-only) counts {mod} {json.dumps(d, sort_keys=True)}"
            )
        print(f"[score-set-c] C={len(c_set)} sha256={C.sha256_file(c_path)}")
        return 0
    c_set = B.load_jsonl(c_path)
    if a.cmd == "rc":
        its = rc_items(
            c_set, B.load_outputs(out_root / "RA-rater"), B.load_outputs(out_root / "RB-rater")
        )
        n = 0
        for mod, m in B.by_modality(its).items():
            n += len(
                B.write_batches(
                    "RC-rater",
                    B.form_batches(m, B.BATCH_SIZE["rater"], seed=f"{B.SEED}:RC"),
                    rubric="rubric-rater.txt",
                    truth={it["item_key"]: it["truth"] for it in m},
                    tag=f"{a.tag}-{mod}",
                    order="source_first",
                )
            )
        print(f"[score-rc] items={len(its)} share={len(its) / max(1, len(c_set)):.3f} batches={n}")
        return 0
    outs = {
        role: validated(role, B.load_outputs(out_root / role)) if (out_root / role).is_dir() else {}
        for role in ("L1-labeller", "L2-labeller", "RA-rater", "RB-rater", "RC-rater")
    }
    rows = C.read_tsv(Path(a.dispatch_log)) if Path(a.dispatch_log).exists() else []
    for ln in report(cands, j1, j2, c_set, outs, rows):
        print(f"[report] {ln}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
