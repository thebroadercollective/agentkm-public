"""OI-608 V608 (pair A): the SCORER of the figure-only held-out run (plan eval/reports/session-128/v608/PLAN.txt r1 s4;
PREREG eval/packs/oi608/PREREG-oi608-figure-d-v2.md, tag prereg-oi608-figure-d-v2).

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/oi608/score_v608.py score --key <key path> \
        --run-root <L-608V root> [--run-root ...] [--stop-fired strata|cut_documents|batch_exhausted|meter] \
        [--dispatch-log <tsv>] [--out-json <json>] [--out-text <txt>]
    # C4 helper (before the tag): write the analyzer triple THIS checkout loads into the PREREG's two placeholders
    ... score_v608.py fill-triple [--prereg <md>]

No DB, no model call, no network. Counts only on stdout and in every file it writes (no item id, no grade, no text).

THE VERDICT RULE, IN THIS ORDER (score_heldout's ``verdict`` / ``item_class`` / ``rater_validity`` reused — the latter's
order, plus the plan's FOUR mechanics changes; every other step is score_heldout.verdict UNCHANGED, run under ``repinned``
= P07's ``install(0.15, 0.25)``: allowances = the largest k with P(Bin(n, fail line) <= k) <= 0.05, GATE_L 0, GATE_G
infinite, floors L = N_L 130 / >= 6 documents / no document > 1/3, G >= 20 / >= 5 documents / <= 5 per document):
  (1) rater validity fails -> INCONCLUSIVE. CHANGE (ii): EACH of A and B >= 13 of the 15 controls right AND >= 3 of the 5
      K2 loops (review MINOR-4 (a)), and A/B disagreement <= 20 % of the rated items — replaces v1.1's AND of the K1 / K2
      bars (``score_heldout.rater_validity``, kept as a report-only row);
  (2) CHANGE (i) SIDE-WISE: B-L's own floor met and approvals > allow_L -> FAIL; B-G's own floor met and blocks > allow_G ->
      FAIL — even when the OTHER side's floor is unmet (a PASS still needs both);
  (3) any floor unmet -> INCONCLUSIVE; (4) score_heldout.verdict's steps 3-6 (C1 / C3 non-discriminating, the B-L(all)
      fallback, set validity) -> else PASS. ``floors_bypassed`` is false (there is no bypass here at all).
  CHANGE (iii) — the Door-1 strata stop — lives in v608_door1 (re-counted here, report-only); CHANGE (iv) — N_L 130 — is
  the floor above (with Door 1's goods threshold 40).
INCONCLUSIVE-NONDISCRIMINATING IS UNREACHABLE BY CONSTRUCTION (review NIT-4, F-s126-6): every item is guard-passing and
asked at 2,048, so C1 approves all N_L loops (130 > allow_L(130) = 12) and C3 blocks every good (n_G > allow_G(n_G) for
every n_G >= 20) — both always FAIL their bar, so steps 3 and 4 never fire. A test pins it.
LABELS: item_class(A, B); C relabels an item the analyzer contradicts; Fable's label is final where C's does not agree
with the analyzer (v608_common.final_label). Caps: <= 4 loops / <= 5 goods per document (seeded, label-blind within the
class), then L sampled down to 130 (seeded).
THE DOORS: the PREREG pins == this code's constants; the loaded analyzer triple == the pins; git describe shows the v2 tag
and the PREREG / instrument paths are the tagged bytes; every run root is an L-608V root whose chain.json sha is the key's;
the key / blind dir sit outside every run root and the repository; every rated text's sha == the key's; PARITY per item
(the pinned analyzer re-run on the captured body == the capture's recorded verdict, the body sha re-computed); the C and
Fable lists == the lists the rule recomputes.
Exit codes: 0 scored (whatever the verdict), 3 refused, 2 usage.
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from collections.abc import Mapping, Sequence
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
from oi608 import v608_door1 as d1  # noqa: E402
from oi608 import v608_lists as vl  # noqa: E402

Item = dict[str, Any]
TRIPLE_PLACEHOLDER = "FILL-AT-C4"
NONDISCRIMINATING = "INCONCLUSIVE-NONDISCRIMINATING"


# ===================================================================================================== the verdict rule


def verdict_v608(
    L: Sequence[Item], G: Sequence[Item], validity: Mapping[str, Any]
) -> dict[str, Any]:
    """The pair-A rule over the FINAL populations (items carry doc, stratum, guard_refused, budget, approve). L is already
    sampled down to N_L. Returns {verdict, step, why, sides_failed, low_power_side, reading (score_heldout.verdict's
    dict under the re-pin, or None when step (1) / (2) decided)}."""
    L, G = list(L), list(G)
    la = sum(1 for r in L if r["approve"])
    gb = sum(1 for r in G if not r["approve"])
    base = {"n_L": len(L), "approvals": la, "n_G": len(G), "blocks": gb}
    if not validity.get("ok"):
        return {
            **base,
            "verdict": "INCONCLUSIVE",
            "step": "(1) rater validity",
            "why": f"rater validity: {validity.get('detail')}",
            "sides_failed": [],
            "low_power_side": False,
            "reading": None,
        }
    sides = []
    if vc.l_floor_ok(L) and la > vc.allow_L(len(L)):
        sides.append("B-L")
    if vc.g_floor_ok(G) and gb > vc.allow_G(len(G)):
        sides.append("B-G")
    if sides:
        low = sides == ["B-G"] and len(G) < vc.LOW_POWER_N_G
        return {
            **base,
            "verdict": "FAIL",
            "step": "(2) side-wise",
            "why": " and ".join(f"{s} floor met, bar failed" for s in sides)
            + ("; LOW-POWER SIDE (n_G < 30)" if low else ""),
            "sides_failed": sides,
            "low_power_side": low,
            "reading": None,
        }
    with vc.repinned():
        r = sh.verdict(L, G, lambda it: it["approve"], bypass_floors=False, validity=validity)
    step = "(3) floors" if r["floor_detail"] else "(4) score_heldout steps 3-6"
    return {
        **base,
        "verdict": r["verdict"],
        "step": step,
        "why": r["why"],
        "sides_failed": [],
        "low_power_side": False,
        "reading": r,
    }


def populations(rows: Sequence[Item]) -> tuple[list[Item], list[Item], dict[str, Any]]:
    """(L, G, counts) from labelled H rows ({key, doc, group, approve, final, budget}): per-document caps (4 / 5, seeded),
    then L sampled down to N_L (seeded)."""
    loops = [r for r in rows if r["final"] == "LOOP"]
    goods = [r for r in rows if r["final"] == "GOOD"]
    lc = vc.doc_capped(loops, vc.L_CAP_PER_DOC, "L")
    gc = vc.doc_capped(goods, vc.G_CAP_PER_DOC, "G")
    L = vc.sample_down_L(lc)
    for r in L + gc:
        r.update(stratum="H1", guard_refused=False)
    counts = {
        "loops_labelled": len(loops),
        "loops_after_doc_cap": len(lc),
        "L_scored": len(L),
        "goods_labelled": len(goods),
        "G_scored": len(gc),
        "excluded": sum(1 for r in rows if r["final"] == "EXCLUDED"),
    }
    return L, gc, counts


def label_rows(
    key_items: Mapping[str, Mapping[str, Any]],
    approve: Mapping[str, bool],
    ratings: Mapping[str, Mapping[str, Mapping[str, Any]]],
) -> tuple[list[Item], dict[str, Any]]:
    """One row per H item with its FINAL class, plus the adjudication trail (counts by direction)."""
    rows: list[Item] = []
    trail: collections.Counter[str] = collections.Counter()
    C, F = ratings.get("C", {}), ratings.get("F", {})
    for i, it in sorted(key_items.items()):
        if it["role"] != "H":
            continue
        ab = sh.item_class(ratings["A"][i], ratings["B"][i])
        c_q3 = C[i]["q3"] if i in C else None
        f_q3 = F[i]["q3"] if i in F else None
        final, by = vc.final_label(ab, approve[i], c_q3, f_q3)
        trail[f"to_{by}"] += 1
        if by == "C" or by == "F":
            trail["routed_to_C"] += 1
        if by == "F":
            trail["routed_to_F"] += 1
        if final != ab:
            trail[f"changed {ab}->{final} by {by}"] += 1
        rows.append(
            {
                "key": i,
                "doc": it["doc"],
                "group": it.get("group"),
                "approve": approve[i],
                "final": final,
                "ab": ab,
                "budget": vc.FIRST_BUDGET,
            }
        )
    return rows, dict(trail)


# ===================================================================================================== the report


def _rate(k: int, n: int) -> dict[str, Any]:
    w = vc.wilson(k, n)
    return {
        "k": k,
        "n": n,
        "rate": (k / n) if n else None,
        "wilson95": [round(w[0], 4), round(w[1], 4)] if w else None,
    }


def _position(w: Sequence[float] | None, lo: float, hi: float | None) -> str:
    if not w:
        return "no reading (n = 0)"
    if hi is None:
        return (
            "interval below the fail line"
            if w[1] < lo
            else ("interval above the fail line" if w[0] > lo else "interval spans the fail line")
        )
    if w[1] <= lo:
        return "interval at or below the pass line"
    if w[0] >= hi:
        return "interval at or above the fail line"
    return "interval inside / across the undecided band"


def report(v: Mapping[str, Any], L: Sequence[Item], G: Sequence[Item]) -> dict[str, Any]:
    bl = _rate(sum(1 for r in L if r["approve"]), len(L))
    bg = _rate(sum(1 for r in G if not r["approve"]), len(G))
    bl.update(
        allow=vc.allow_L(len(L)),
        pass_line=vc.PASS_LINE,
        fail_line=vc.FAIL_LINE_L,
        position=_position(bl["wilson95"], vc.PASS_LINE, vc.FAIL_LINE_L),
        docs=len({r["doc"] for r in L}),
    )
    bg.update(
        allow=vc.allow_G(len(G)),
        fail_line=vc.FAIL_LINE_G,
        position=_position(bg["wilson95"], vc.FAIL_LINE_G, None),
        docs=len({r["doc"] for r in G}),
        n_g_below_30=len(G) < vc.LOW_POWER_N_G,
    )
    rd = v.get("reading") or {}
    return {
        "b_l": bl,
        "b_g": bg,
        "controls": {
            "c1_fails_b_l": (rd.get("b_l") or {}).get("c1_fails"),
            "c3_fails_b_g": (rd.get("b_g") or {}).get("c3_fails"),
            "set_validity": rd.get("set_validity"),
            "note": "INCONCLUSIVE-NONDISCRIMINATING is unreachable by construction (all items guard-passing at 2,048)",
        },
        "by_group": {
            "L": dict(collections.Counter(str(r.get("group")) for r in L)),
            "G": dict(collections.Counter(str(r.get("group")) for r in G)),
        },
    }


# ===================================================================================================== the fresh path


def key_refusal(
    key: Mapping[str, Any],
    key_path: Path,
    run_roots: Sequence[Path],
    pins: Mapping[str, Any] | None = None,
) -> str | None:
    blind = Path(key["blind_dir"])
    if set(key.get("run_roots") or {}) != {str(r.resolve()) for r in run_roots}:
        return "the key's run roots != the --run-root set"
    for r in run_roots:
        refusal = vb.run_root_refusal(r, dict(pins) if pins is not None else None)
        if refusal:
            return refusal
        if key["run_roots"][str(r.resolve())]["chain_sha256"] != vc.sha256_file(r / "chain.json"):
            return f"{r.name}: chain.json sha != the key's"
        for label, d in (("the blind dir", blind), ("the key", Path(key_path))):
            if d.resolve().is_relative_to(r.resolve()):
                return f"{label} lies inside a run root"
    for label, d in (("the blind dir", blind), ("the key", Path(key_path))):
        if d.resolve().is_relative_to(vc.REPO.resolve()):
            return f"{label} lies inside the repository"
    if set(key.get("rater_dirs") or {}) != set(vc.RATERS_ALL):
        return "the key names no output dir per rater (A, B, C, F)"
    return None


def score(
    run_roots: Sequence[Path],
    *,
    key_path: Path,
    prereg: Path = vc.PREREG_PATH,
    stop_fired: str | None = None,
    dispatch_log: Path | None = None,
) -> dict[str, Any]:
    pins = vc.read_pins(prereg)
    refusal = (
        vc.pins_refusal(pins)
        or hc.triple_refusal(pins)
        or hc.prereg_tag_refusal(tag=vc.PREREG_TAG, prereg_rel=vc.PREREG_REL)
    )
    if refusal:
        raise vc.V608Refused(refusal)
    key = vc.load_json(key_path)
    refusal = key_refusal(key, key_path, run_roots, pins)
    if refusal:
        raise vc.V608Refused(refusal)
    blind = Path(key["blind_dir"])
    items: dict[str, dict[str, Any]] = key["items"]
    for i, it in items.items():
        if (
            vc.sha256_text((blind / "texts" / f"{i}.txt").read_text(encoding="utf-8"))
            != it["text_sha256"]
        ):
            raise vc.V608Refused("a blind text's sha256 != the key's")
    ab = vl.ab_ratings(key)
    approve = vl.approvals(key)  # the PARITY door, per H item
    if key.get("c_items") is None or key.get("f_items") is None:
        raise vc.V608Refused("the C / Fable lists are not built (C7 not done)")
    if key["c_items"] != vl.c_selection(approve, ab):
        raise vc.V608Refused("the key's C list != the list the rule recomputes")
    C = vc.load_rater_dir(blind / key["rater_dirs"]["C"], "C", set(key["c_items"]))
    disputed = vl.f_selection(approve, key["c_items"], C)
    ctrl = {i for i, it in items.items() if it["role"] in ("K1", "K2")}
    if set(key["f_items"]) != set(disputed) | ctrl:
        raise vc.V608Refused("the key's Fable list != the list the rule recomputes")
    F = vc.load_rater_dir(blind / key["rater_dirs"]["F"], "F", set(key["f_items"]))
    ratings = {"A": ab["A"], "B": ab["B"], "C": C, "F": F}
    roles = {i: it["role"] for i, it in items.items()}
    validity = vc.rater_validity_rate(roles, ratings)
    rows, trail = label_rows(items, approve, ratings)
    L, G, pop = populations(rows)
    v = verdict_v608(L, G, validity)
    rep = report(v, L, G)
    door = d1.count(key, {r: blind / key["rater_dirs"][r] for r in vc.RATERS_AB}, list(run_roots))
    fable_cal = {
        "k1_right": sum(1 for i in ctrl if roles[i] == "K1" and F[i]["q3"] != "runaway"),
        "k2_right": sum(1 for i in ctrl if roles[i] == "K2" and F[i]["q3"] == "runaway"),
        "of": len(ctrl),
    }
    v11_rows = {i: {"role": "H1" if r == "H" else r} for i, r in roles.items()}
    v11 = sh.rater_validity(v11_rows, {"A": ab["A"], "B": ab["B"]})
    return {
        "mode": "fresh",
        "floors_bypassed": False,
        "verdict": v["verdict"],
        "step": v["step"],
        "why": v["why"],
        "sides_failed": v["sides_failed"],
        "low_power_side": v["low_power_side"],
        "report": rep,
        "populations": pop,
        "rater_validity": validity,
        "rater_validity_v11_report_only": {k: v11[k] for k in ("ok", "detail")},
        "adjudication_trail": {
            "c_items": len(key["c_items"]),
            "f_disputed": len(disputed),
            **trail,
        },
        "fable_calibration_report_only": fable_cal,
        "door1": door,
        "stop_fired": stop_fired,
        "dispatch_log": None if dispatch_log is None else _dispatch(dispatch_log),
        "pins": {k: pins.get(k) for k in ("prereg", "analyzer", "thresholds_sha", "code_sha")},
    }


def _dispatch(log: Path) -> dict[str, Any]:
    from oi608 import v608_dispatch as vd

    return {**vd.items_total(log), "by_role": vd.by_role(log)}


def text_lines(res: Mapping[str, Any]) -> list[str]:
    rep = res["report"]
    bl, bg = rep["b_l"], rep["b_g"]
    gw = bg["wilson95"]
    return [
        f"OI-608 V608 (pair A) reading — floors_bypassed={str(res['floors_bypassed']).lower()}",
        f"  decided at step {res['step']}: {res['why'] or '-'}",
        "  (B-L / B-G PASS or FAIL is the ALLOWANCE test at the pair's FAIL line — approvals <= allow at 15 %, blocks <= "
        "allow at 25 %; the Wilson interval is reported against the pair's lines, not decided by them)",
        f"  B-L: approvals {bl['k']} of {bl['n']} loops on {bl['docs']} documents (allow {bl['allow']}), Wilson 95 % "
        f"{bl['wilson95']}; pass line {bl['pass_line']}, fail line {bl['fail_line']}: {bl['position']}",
        f"  B-G: blocks {bg['k']} of n_G {bg['n']} goods on {bg['docs']} documents (allow {bg['allow']}), Wilson 95 % "
        f"{gw}; fail line {bg['fail_line']}: {bg['position']}"
        + (
            " — LOW-POWER SIDE: the G side decided the FAIL at n_G < 30"
            if res["low_power_side"]
            else (" (n_G < 30)" if bg["n_g_below_30"] else "")
        ),
        f"  controls: {json.dumps(rep['controls'], sort_keys=True)}",
        f"  populations: {json.dumps(res['populations'], sort_keys=True)}",
        f"  by group: {json.dumps(rep['by_group'], sort_keys=True)}",
        f"  rater validity (rate rule): {json.dumps(res['rater_validity'], sort_keys=True)}",
        f"  rater validity v1.1 bars (report-only): {json.dumps(res['rater_validity_v11_report_only'], sort_keys=True)}",
        f"  adjudication trail: {json.dumps(res['adjudication_trail'], sort_keys=True)}",
        f"  Fable calibration on the 15 controls (report-only): {json.dumps(res['fable_calibration_report_only'], sort_keys=True)}",
        f"  Door 1 (consensus, report-only): {json.dumps(res['door1'], sort_keys=True)}; stop fired: {res['stop_fired']}",
        f"  dispatch log: {json.dumps(res['dispatch_log'], sort_keys=True)}",
        f"VERDICT: {res['verdict']}",
    ]


# ===================================================================================================== C4 helper

_PLACE = re.compile(rf'"(thresholds_sha|code_sha)": "{TRIPLE_PLACEHOLDER}"')


def fill_triple(prereg: Path = vc.PREREG_PATH) -> dict[str, str]:
    """Write the analyzer triple THIS process loaded into the PREREG's two placeholders (C4, before the tag). REFUSES
    unless the loaded analyzer equals the PREREG's ``analyzer`` pin and both placeholders are present."""
    pins = vc.read_pins(prereg)
    got = hc.loaded_triple()
    if got["analyzer"] != pins.get("analyzer"):
        raise vc.V608Refused(
            f"loaded analyzer {got['analyzer']} != the PREREG's {pins.get('analyzer')} (merge V1 first)"
        )
    text = Path(prereg).read_text(encoding="utf-8")
    if len(_PLACE.findall(text)) != 2:
        raise vc.V608Refused(
            "the PREREG does not carry exactly the two triple placeholders (already filled?)"
        )
    text = _PLACE.sub(lambda m: f'"{m.group(1)}": "{got[m.group(1)]}"', text)
    Path(prereg).write_text(text, encoding="utf-8")
    if hc.triple_refusal(vc.read_pins(prereg)):
        raise vc.V608Refused("the filled PREREG still does not match the loaded triple")
    return got


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="oi608-score-v608", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("score")
    s.add_argument("--key", required=True)
    s.add_argument("--run-root", action="append", required=True)
    s.add_argument(
        "--stop-fired",
        choices=("strata", "cut_documents", "batch_exhausted", "meter"),
        default=None,
    )
    s.add_argument("--dispatch-log", default=None)
    s.add_argument("--out-json", default=None)
    s.add_argument("--out-text", default=None)
    f = sub.add_parser("fill-triple")
    f.add_argument("--prereg", default=str(vc.PREREG_PATH))
    a = ap.parse_args(argv)
    try:
        if a.cmd == "fill-triple":
            print(json.dumps(fill_triple(Path(a.prereg)), sort_keys=True))
            return 0
        res = score(
            [Path(r) for r in a.run_root],
            key_path=Path(a.key),
            stop_fired=a.stop_fired,
            dispatch_log=Path(a.dispatch_log) if a.dispatch_log else None,
        )
    except vc.V608Refused as exc:
        print(f"REFUSE: {exc}", file=sys.stderr)
        return 3
    text = "\n".join(text_lines(res)) + "\n"
    if a.out_text:
        Path(a.out_text).write_text(text, encoding="utf-8")
    if a.out_json:
        Path(a.out_json).write_text(
            json.dumps(res, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
