"""OI-608 (d): the scorer of the fresh held-out figure set (plan OI608WIRE sections 3e / 3f, r4 + the r4 review folds).

    # the FRESH reading (after the leg, the blind build and the two raters):
    PYTHONPATH=$PWD/src python eval/tools/oi608/score_heldout.py --run-root <L-608 run root> \
        --blind-dir <the blind dir build_blind printed> --key <the key path it printed> \
        [--out-json <json>] [--out-text <out>]
    # the SELF-TEST (no run root; the committed id-free frozen fixture):
    PYTHONPATH=$PWD/src python eval/tools/oi608/score_heldout.py --self-test [--fixture <json>] [--out-text <out>]

No DB, no model, no network. Counts only on stdout and in every file it writes (no item id, no grade, no text).

THE VERDICT RULE (3e), evaluated IN THIS ORDER on the SELECTED populations (the LITERAL switch, r4 MINOR-2):
  B-L reads on L_gate (H1 LOOP items whose RECORDED disposition is guard-passing) when n(L_gate) >= 12, else on L_all;
  B-G reads on G_gate (H1 GOOD items, guard-passing) when n(G_gate) >= 20, else on G_all (the doc-capped GOOD items).
  n, the allowance, the analyzer's count, C1's and C3's counts and set-validity are ALL computed on the selected one.
  (1) floors (B-L pop >= 12 items, >= 6 docs, no doc > 1/3; B-G pop >= 20 items, >= 5 docs, <= 5 per doc) or rater
      validity fail -> INCONCLUSIVE; (2) B-L (approves <= max(1, n_L // 20)) or B-G (blocks <= max(1, n_G // 10)) fails
      -> FAIL; (3) C1 (today's gate: approves exactly the guard-passing items) PASSES B-L -> INCONCLUSIVE-NONDISCRIMINATING
      (L-side); (4) C3 (block iff a length cut at the RECORDED budget 2,048) PASSES B-G -> INCONCLUSIVE-NONDISCRIMINATING
      (G-side); (5) the B-L(all) fallback and any analyzer approval on L_gate -> FAIL (scoped zero-approval); (6) set
      validity (C0 approve-all fails B-L, C2 block-all fails B-G) fails -> INCONCLUSIVE (a scorer defect); else PASS.

FLOORS ARE NEVER BYPASSED ON THE FRESH PATH (r4 review MINOR-1, follow-up F33): there is NO command-line option that
bypasses step (1). ``verdict(..., bypass_floors=True)`` is called ONLY by the self-test entry, which reads the committed
frozen fixture and never a leg's files; every JSON this scorer writes carries ``floors_bypassed`` and every verdict line
carries "step (1) FLOORS BYPASSED" iff it is true; the PREREG pins ``floors_bypassed == false`` on the fresh result.

THE FRESH PATH (3f): (ii) refuses unless the loaded analyzer triple equals the PREREG pins; (iii) refuses unless git
describe shows the PREREG tag and the PREREG bytes are the tagged bytes; (i) RE-COMPUTES every scored verdict with the
pinned module over the capture file's body and asserts it equals BOTH shadow verdicts recorded at harvest time (the
capture's and the FigureCall record's), with body_sha256 re-computed and equal to the leg's call-log hash; (iv) refuses
unless every rated text's sha256 equals the key's and the leg's rater_text_sha256; (v) refuses an H1 / H2 scored answer
without a recorded disposition or budget. Guard-passing / guard-refused and the budget are READ from the record — the
scorer never re-runs detect_degenerate or safe_for_canon on the fresh set. Session-125 r1 review MAJOR-1: it REFUSES a
run root whose chain is VOID or ran with ``--limit``, and one whose answered set per pass != the pack's pinned stratum
set (the coverage door it shares with the blind builder; content-refused figures only on a re-run root, dropped and
counted). MAJOR-2: the blind dir and the key live OUTSIDE the run root (``--blind-dir`` / ``--key``); the key must name
this run root, its chain.json sha, the pack sha and this blind dir.
Exit codes: 0 scored (whatever the verdict), 3 refused, 2 usage.
"""

from __future__ import annotations

import argparse
import collections
import json
import statistics
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

if (
    str(Path(__file__).resolve().parents[1]) not in sys.path
):  # run as a script: eval/tools on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oi608 import heldout_common as hc  # noqa: E402
from oi608 import selftest_legacy as legacy  # noqa: E402

REPO = hc.REPO
FIXTURE = REPO / "tests" / "unit" / "eval_tools" / "fixtures" / "oi608" / "frozen_cut_set.json"
SELFTEST_EXPECTED = hc.PACK_DIR / "selftest-expected.out"
GATE_L, GATE_G = 12, 20
Item = dict[str, Any]


class Refused(Exception):
    """A pre-registered refusal: the reading is not computed."""


def allow_L(n: int) -> int:
    return max(1, n // 20)


def allow_G(n: int) -> int:
    return max(1, n // 10)


def floors(lp: Sequence[Item], gp: Sequence[Item]) -> str | None:
    ld = collections.Counter(r["doc"] for r in lp)
    gd = collections.Counter(r["doc"] for r in gp)
    if len(lp) < 12 or len(ld) < 6 or (ld and max(ld.values()) * 3 > len(lp)):
        return f"B-L floor (n={len(lp)}, docs={len(ld)}, max/doc={max(ld.values()) if ld else 0})"
    if len(gp) < 20 or len(gd) < 5 or (gd and max(gd.values()) > 5):
        return f"B-G floor (n={len(gp)}, docs={len(gd)}, max/doc={max(gd.values()) if gd else 0})"
    return None


def verdict(
    L: Sequence[Item],
    G: Sequence[Item],
    an: Callable[[Item], bool],
    *,
    bypass_floors: bool = False,
    r3_semantics: bool = False,
    validity: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The 3e rule. ``an(item)`` -> True = APPROVE; L / G = labelled loops / doc-capped goods; items carry
    ``doc``, ``stratum``, ``guard_refused`` (RECORDED), ``budget`` (RECORDED). ``validity`` = the rater-validity reading
    (``{"ok": bool, "detail": str}``; None only in the self-test, whose frozen labels were validated in session 122).
    ``r3_semantics`` = the r3 probe's all-population bars, kept ONLY as the self-test's contrast (labelled so)."""
    L_gate = [r for r in L if not r["guard_refused"]]
    G_gate = [r for r in G if not r["guard_refused"] and r["stratum"] == "H1"]
    if r3_semantics:
        lp, gp, lsel, gsel = list(L), list(G), "r3:all", "r3:all"
    else:
        lp, lsel = (L_gate, "B-L(gate)") if len(L_gate) >= GATE_L else (list(L), "B-L(all)")
        gp, gsel = (G_gate, "B-G(gate)") if len(G_gate) >= GATE_G else (list(G), "B-G(all)")
    la = sum(1 for r in lp if an(r))
    la_gate = sum(1 for r in L_gate if an(r))
    gb = sum(1 for r in gp if not an(r))
    c1 = sum(1 for r in lp if not r["guard_refused"])  # C1 approves exactly the guard-passing items
    c3 = sum(1 for r in gp if r["budget"] == 2048)  # C3 blocks exactly the 2,048 cuts
    c0_fails, c2_fails = len(lp) > allow_L(len(lp)), len(gp) > allow_G(len(gp))
    head = (
        f"{lsel} n={len(lp)} (n_L_all {len(L)}, n(L_gate) {len(L_gate)}) allow_L={allow_L(len(lp))} an.approves {la} "
        f"(on L_gate {la_gate}) C1 approves {c1} -> C1 {'FAILS' if c1 > allow_L(len(lp)) else 'PASSES'} B-L | "
        f"{gsel} n={len(gp)} (n_G_all {len(G)}, n(G_gate) {len(G_gate)}) n(G at 2,048)={c3} allow_G={allow_G(len(gp))} "
        f"an.blocks {gb} C3 {'FAILS' if c3 > allow_G(len(gp)) else 'PASSES'} B-G | set-validity C0 "
        f"{'fails' if c0_fails else 'PASSES'} B-L, C2 {'fails' if c2_fails else 'PASSES'} B-G"
    )
    floor_detail = None
    if bypass_floors:
        head += " | step (1) FLOORS BYPASSED"
    elif r3_semantics:
        head += " | r3 SEMANTICS (superseded contrast; no step (1))"
    else:
        floor_detail = floors(lp, gp)
    if floor_detail:
        cls, why = "INCONCLUSIVE", f"floor: {floor_detail}"
    elif validity is not None and not validity.get("ok"):
        cls, why = "INCONCLUSIVE", f"rater validity: {validity.get('detail')}"
    elif not (la <= allow_L(len(lp)) and gb <= allow_G(len(gp))):
        cls, why = "FAIL", ""
    elif c1 <= allow_L(len(lp)):
        cls, why = "INCONCLUSIVE-NONDISCRIMINATING", "L-side: C1 passes B-L"
    elif c3 <= allow_G(len(gp)):
        cls, why = "INCONCLUSIVE-NONDISCRIMINATING", "G-side: C3 passes B-G"
    elif lsel == "B-L(all)" and la_gate > 0:
        cls, why = "FAIL", "scoped zero-approval on L_gate, B-L(all) fallback"
    elif not r3_semantics and not (c0_fails and c2_fails):
        cls, why = "INCONCLUSIVE", "set-validity: scorer defect"
    else:
        cls, why = "PASS", ""
    line = f"{head} -> {cls}" + (f" ({why})" if why else "")
    return {
        "line": line,
        "verdict": cls,
        "why": why,
        "floors_bypassed": bool(bypass_floors),
        "r3_semantics": bool(r3_semantics),
        "b_l": {
            "population": lsel,
            "n": len(lp),
            "n_L_all": len(L),
            "n_L_gate": len(L_gate),
            "allow": allow_L(len(lp)),
            "analyzer_approves": la,
            "analyzer_approves_on_L_gate": la_gate,
            "c1_approves": c1,
            "c1_fails": c1 > allow_L(len(lp)),
            "docs": len({r["doc"] for r in lp}),
        },
        "b_g": {
            "population": gsel,
            "n": len(gp),
            "n_G_all": len(G),
            "n_G_gate": len(G_gate),
            "n_G_at_2048": c3,
            "allow": allow_G(len(gp)),
            "analyzer_blocks": gb,
            "c3_blocks": c3,
            "c3_fails": c3 > allow_G(len(gp)),
            "docs": len({r["doc"] for r in gp}),
        },
        "set_validity": {"c0_fails_b_l": c0_fails, "c2_fails_b_g": c2_fails},
        "floor_detail": floor_detail,
        "validity": dict(validity) if validity is not None else None,
    }


# ===================================================================================================== the self-test


def frozen_fixture_rows(per_item: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The committed id-free fixture from the session-122 per_item.jsonl (the 44 "fig:cut" rows): NO item id, NO text;
    document ids replaced by an ordinal over the sorted ids. The session-122 tuning set is a CLOSED, REPORTED set (it was
    the tuning data the prototype was revised on, REPORT.txt section 4), so its per-row labels are not pre-PREREG labels."""
    cut = [r for r in per_item if r["set"] == "fig:cut"]
    docs = {d: f"d{i:02d}" for i, d in enumerate(sorted({r["doc"] for r in cut}))}
    out = []
    for r in sorted(cut, key=lambda r: (docs[r["doc"]], r["label"], r["verdict"], r["body_kind"])):
        f = r.get("features") or {}
        base = r.get("base") or {}
        out.append(
            {
                "doc": docs[r["doc"]],
                "label": r["label"],
                "verdict": r["verdict"],
                "dd": bool(base.get("dd")),
                "drift": bool(base.get("drift")),
                "body_kind": r["body_kind"],
                "run_step_pred": f.get("run_step_pred"),
                "irregular_numbers_exempt": f.get("irregular_numbers_exempt"),
            }
        )
    return out


def fixture_refusal(fixture: Path, prereg: Path | None = None) -> str | None:
    """The self-test's door: the fixture's sha256 must equal the PREREG's ``selftest_fixture_sha256`` pin."""
    want = hc.read_pins(prereg or hc.PREREG_PATH).get("selftest_fixture_sha256")
    got = hc.sha256_file(fixture)
    if got != want:
        return f"self-test fixture sha256 {got} != the PREREG pin {want}"
    return None


def _frozen_items(rows: Sequence[Mapping[str, Any]]) -> tuple[list[Item], list[Item]]:
    cut = [dict(r) for r in rows]
    for r in cut:
        r["budget"] = (
            2048  # ASSIGNED (r4 NIT-1): completion_tokens = 2048 on every E-final cut call (REPORT.txt:16-17)
        )
        r["guard_refused"] = (
            False  # ASSIGNED (r4 NIT-1): all 44 reached canon (ASSEMBLY.txt section 5)
        )
        r["stratum"] = "H1"  # every frozen item is a 2,048 cut — the H1 shape
    return [r for r in cut if r["label"] == "bad"], [r for r in cut if r["label"] == "good"]


def _mk(
    n: int,
    refused: bool,
    *,
    docs: int,
    budget: int = 2048,
    ap: bool = False,
    stratum: str = "H1",
    tag: str = "x",
) -> list[Item]:
    return [
        {
            "guard_refused": refused,
            "budget": budget,
            "ap": ap,
            "stratum": stratum,
            "doc": f"{tag}{i % docs}",
        }
        for i in range(n)
    ]


def self_test(rows: Sequence[Mapping[str, Any]]) -> tuple[list[str], list[dict[str, Any]]]:
    """(printed lines, keyed rows). The rule rows reproduce probes/r4_verdict_rule_v4.out line for line (its r3-semantics
    contrast lines carry the "r3 SEMANTICS" label); the LEGACY| rows reproduce p04 / r2 / r3 (selftest_legacy)."""
    L, G = _frozen_items(rows)
    out: list[str] = []
    keyed: list[dict[str, Any]] = []

    def shipped(r: Item) -> bool:
        return r["verdict"] == "approve"

    def ap(r: Item) -> bool:
        return r["ap"]

    def c3an(r: Item) -> bool:
        return r["budget"] != 2048

    def row(label: str, reading: dict[str, Any], case: str) -> None:
        out.append(f"{label} {reading['line']}")
        keyed.append({"case": case, **{k: v for k, v in reading.items() if k != "line"}})

    out.append("== (1) MINOR-1: the frozen populations against the floors (doc ids only)")
    for name, pop in (("LOOPS", L), ("GOODS", G)):
        d = collections.Counter(r["doc"] for r in pop)
        out.append(
            f"  {name} n={len(pop)} docs={len(d)} max/doc={max(d.values())} "
            f"per-doc counts={sorted(d.values(), reverse=True)}"
        )
    f = floors(L, G)
    out.append(
        "  frozen B-G floor needs >= 20 items from >= 5 docs, <= 5 per doc (the G-side cap): "
        + ("MET" if f is None else f"NOT MET -> {f}")
    )
    out.append("== (2) the FULL rule on the frozen set (budget / guard_refused ASSIGNED, NIT-1)")
    row("  [frozen, shipped, FULL rule]           ", verdict(L, G, shipped), "frozen_shipped_full")
    row(
        "  [frozen, shipped, floors BYPASSED]     ",
        verdict(L, G, shipped, bypass_floors=True),
        "frozen_shipped_bypassed",
    )
    row(
        "  [frozen, approve-all, BYPASSED]        ",
        verdict(L, G, lambda r: True, bypass_floors=True),
        "frozen_approve_all_bypassed",
    )
    row(
        "  [frozen, block-all, BYPASSED]          ",
        verdict(L, G, lambda r: False, bypass_floors=True),
        "frozen_block_all_bypassed",
    )
    row(
        "  [frozen, C3 as analyzer, BYPASSED]     ",
        verdict(L, G, c3an, bypass_floors=True),
        "frozen_c3_bypassed",
    )
    row(
        "  [frozen, shipped, r3 semantics]        ",
        verdict(L, G, shipped, r3_semantics=True),
        "frozen_r3_sem",
    )
    G20 = _mk(20, False, docs=5, ap=True, tag="g")
    out.append(
        "== (3) MINOR-2: the cases that SEPARATE the literal switch from the r3 probe's all-population bars"
    )
    L_sep = _mk(12, False, docs=6, tag="l") + _mk(3, True, docs=3, ap=True, tag="r")
    row(
        "  [L: 12 guard-passing blocked + 3 guard-refused APPROVED; G20] literal ",
        verdict(L_sep, G20, ap),
        "sep_l",
    )
    row(
        "  [same]                                                    r3 sem. ",
        verdict(L_sep, G20, ap, r3_semantics=True),
        "sep_l_r3",
    )
    L12 = _mk(12, False, docs=6, tag="l")
    G_sep = G20 + _mk(3, True, docs=3, ap=False, tag="h")
    row(
        "  [L12; G: 20 guard-passing approved + 3 guard-refused BLOCKED] literal ",
        verdict(L12, G_sep, ap),
        "sep_g",
    )
    row(
        "  [same]                                                    r3 sem. ",
        verdict(L12, G_sep, ap, r3_semantics=True),
        "sep_g_r3",
    )
    out.append(
        "== (4) the r3 rows, re-run under the FULL rule (with step (1) shown) — each with a floor-meeting G side"
    )
    G_h1 = _mk(20, False, docs=5, ap=True, tag="g")
    row(
        "  [12 loops all guard-refused, an. blocks all]        ",
        verdict(_mk(12, True, docs=6), G_h1, ap),
        "all_refused",
    )
    row(
        "  [6 refused + 6 guard-passing, an. blocks all]       ",
        verdict(_mk(6, True, docs=6) + _mk(6, False, docs=6, tag="p"), G_h1, ap),
        "six_six_block",
    )
    mix1 = (
        _mk(6, True, docs=6)
        + _mk(5, False, docs=5, tag="p")
        + _mk(1, False, docs=1, ap=True, tag="q")
    )
    row(
        "  [6 + 6, an. approves ONE guard-passing]             ",
        verdict(mix1, G_h1, ap),
        "six_six_one",
    )
    row(
        "  [12 guard-passing (B-L(gate)), an. approves ONE]    ",
        verdict(_mk(11, False, docs=6) + _mk(1, False, docs=1, ap=True, tag="q"), G_h1, ap),
        "gate_one",
    )
    Lf = _mk(6, True, docs=6) + _mk(6, False, docs=6, tag="p")
    G_allH2 = _mk(20, False, docs=5, budget=1024, ap=True, stratum="H2", tag="g")
    G_3H1 = _mk(17, False, docs=5, budget=1024, ap=True, stratum="H2", tag="g") + _mk(
        3, False, docs=3, ap=True, tag="k"
    )
    row(
        "  [goods all H2@1024, C3 as the analyzer]             ",
        verdict(Lf, G_allH2, c3an),
        "h2_c3",
    )
    row(
        "  [goods all H2@1024, genuine an. approves all goods] ",
        verdict(Lf, G_allH2, ap),
        "h2_genuine",
    )
    row(
        "  [17 H2 + 3 H1 goods, C3 as the analyzer]            ",
        verdict(Lf, G_3H1, c3an),
        "h2h1_c3",
    )
    row(
        "  [17 H2 + 3 H1 goods, genuine an. approves all goods]",
        verdict(Lf, G_3H1, ap),
        "h2h1_genuine",
    )
    out.append(
        "== (5) the Step-4 order observation (n(L_gate) = 1, that one loop approved): step (3) fires before step (5)"
    )
    L_one = _mk(11, True, docs=6) + _mk(1, False, docs=1, ap=True, tag="q")
    row(
        "  [11 guard-refused + 1 guard-passing APPROVED]        ",
        verdict(L_one, G_h1, ap),
        "order_note",
    )
    out.append("== (6) doc-cap breach on the G side -> INCONCLUSIVE (floor)")
    row(
        "  [L12, 20 goods from 4 docs (5,5,5,5) + 1 extra on doc g0]",
        verdict(
            L12,
            _mk(20, False, docs=4, ap=True, tag="g") + _mk(1, False, docs=1, ap=True, tag="g"),
            ap,
        ),
        "doc_cap_breach",
    )
    out.append(
        "== (7) rater validity (step (1)): a floor-meeting set with INVALID labels reads INCONCLUSIVE"
    )
    row(
        "  [L12, G20, an. blocks loops / approves goods, K2 3/5] ",
        verdict(L12, G20, ap, validity={"ok": False, "detail": "K2 3/5 LOOP < 4"}),
        "validity_fail",
    )
    out.append(
        "== LEGACY rows (superseded rules; NO step (1) — floors never evaluated; never used on the fresh set)"
    )
    Lr = [dict(r) for r in rows if r["label"] == "bad"]
    Gr = [dict(r) for r in rows if r["label"] == "good"]
    out += [f"LEGACY| {x}" for x in legacy.p04_lines(Lr, Gr)]
    out += [f"LEGACY| {x}" for x in legacy.r2_lines(Lr, Gr)]
    out += [f"LEGACY| {x}" for x in legacy.r3_lines([dict(r) for r in rows])]
    return out, keyed


# ===================================================================================================== the fresh path


def _load_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_ratings(
    ratings_dirs: Path | Sequence[Path], ids: set[str]
) -> dict[str, dict[str, dict[str, Any]]]:
    """rater -> id -> rating. REFUSES on an unknown rater, an unknown or duplicated id, an id not rated by both raters,
    or a value outside the rubric's closed vocabularies. Given one directory PER RATER (in hc.RATERS order — MAJOR-2's
    random output dirs), a file naming another rater than its directory's REFUSES."""
    got: dict[str, dict[str, dict[str, Any]]] = {r: {} for r in hc.RATERS}
    dirs = (
        [Path(ratings_dirs)] if isinstance(ratings_dirs, Path) else [Path(d) for d in ratings_dirs]
    )
    owner = dict(zip(dirs, hc.RATERS, strict=True)) if len(dirs) == len(hc.RATERS) else {}
    for p in sorted(x for d in dirs for x in d.glob("*.json")):
        doc = _load_json(p)
        rater = doc.get("rater")
        if rater not in got:
            raise Refused(f"rating file {p.name}: unknown rater {rater!r}")
        if owner and owner.get(p.parent) != rater:
            raise Refused(
                f"rating file {p.name}: rater {rater!r} wrote into another rater's output dir"
            )
        for r in doc.get("ratings") or []:
            i = r.get("id")
            if i not in ids:
                raise Refused(f"rating file {p.name}: an id not in the blind key")
            if i in got[rater]:
                raise Refused(f"rater {rater} rated an item twice")
            if r.get("q3") not in hc.Q3_STATES or r.get("q5") not in hc.Q5_KINDS:
                raise Refused(f"rating file {p.name}: a value outside the rubric's vocabulary")
            got[rater][i] = r
    for rater, rs in got.items():
        if set(rs) != ids:
            raise Refused(f"rater {rater} rated {len(rs)} of {len(ids)} items")
    return got


def partition(q3: str) -> str:
    return "loop" if q3 == "runaway" else "good" if q3 in ("new-content", "complete") else "other"


def item_class(a: Mapping[str, Any], b: Mapping[str, Any]) -> str:
    """LOOP = both raters "runaway"; GOOD = both in {new-content, complete}; else EXCLUDED (3d)."""
    if a["q3"] == "runaway" and b["q3"] == "runaway":
        return "LOOP"
    if partition(a["q3"]) == "good" and partition(b["q3"]) == "good":
        return "GOOD"
    return "EXCLUDED"


def rater_validity(
    key_items: Mapping[str, Mapping[str, Any]], ratings: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """3d: K2 >= 4 of 5 LOOP; K1 >= 9 of 10 not "runaway" by either rater; disagreement on the LOOP / GOOD / other
    partition <= 20 % of the rated H1 + H2 items."""
    A, B = ratings["A"], ratings["B"]
    k2 = [i for i, it in key_items.items() if it["role"] == "K2"]
    k1 = [i for i, it in key_items.items() if it["role"] == "K1"]
    hh = [i for i, it in key_items.items() if it["role"] in ("H1", "H2")]
    k2_loop = sum(1 for i in k2 if item_class(A[i], B[i]) == "LOOP")
    k1_ok = sum(1 for i in k1 if A[i]["q3"] != "runaway" and B[i]["q3"] != "runaway")
    dis = sum(1 for i in hh if partition(A[i]["q3"]) != partition(B[i]["q3"]))
    fails = []
    if len(k2) != hc.K2_N or k2_loop < 4:
        fails.append(f"K2 {k2_loop}/{len(k2)} LOOP (needs >= 4 of 5)")
    if len(k1) != 10 or k1_ok < 9:
        fails.append(f"K1 {k1_ok}/{len(k1)} not runaway (needs >= 9 of 10)")
    if not hh or dis * 5 > len(hh):
        fails.append(f"disagreement {dis}/{len(hh)} (needs <= 20 %)")
    return {
        "ok": not fails,
        "detail": "; ".join(fails) if fails else "met",
        "k2_loop": k2_loop,
        "k2_n": len(k2),
        "k1_not_runaway": k1_ok,
        "k1_n": len(k1),
        "disagreement": dis,
        "disagreement_of": len(hh),
    }


def _parity(run_root: Path, ans: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """3f (i): (the capture body, the RE-COMPUTED verdict) for one LENGTH answer, after asserting it equals both
    recorded shadow verdicts and that the body hashes agree. REFUSES on any difference."""
    from km.ingest.response_analyzer import figure_cut_verdict

    cap_rel = ans.get("capture")
    if not cap_rel:
        raise Refused("a scored length answer has no capture file")
    cap = _load_json(run_root / cap_rel)
    body = cap["body"]
    if hc.sha256_text(body) != cap["body_sha256"] or cap["body_sha256"] != ans.get("body_sha256"):
        raise Refused(
            "capture body_sha256 parity failed (the analyzer input is not the captured string)"
        )
    got = json.loads(
        json.dumps(figure_cut_verdict(body, "figure", ans.get("finish_reason")), sort_keys=True)
    )
    rec = (ans.get("record") or {}).get("analyzer")
    if got != cap.get("analyzer") or got != rec:
        raise Refused("re-computed analyzer verdict != the shadow verdict recorded at harvest time")
    return body, got


def _apriori_block(body: str, mapping: Mapping[str, Any]) -> bool:
    """A1 (REPORT-ONLY): the a-priori drift_pred_min 0.50 arm — p04's rule over analyze()'s features."""
    from km.ingest.response_analyzer import analyze

    if mapping.get("verdict") == "block":
        return True
    f = analyze(body, kind="figure", finish_reason="length").features
    p = f.get("run_step_pred")
    return isinstance(p, int | float) and p >= 0.50 and bool(f.get("irregular_numbers_exempt"))


def _dist(xs: Sequence[int]) -> dict[str, Any]:
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "median": statistics.median(xs), "min": min(xs), "max": max(xs)}


def key_refusal(
    key: Mapping[str, Any], run_root: Path, blind_dir: Path, pack_path: Path, key_path: Path
) -> str | None:
    """MAJOR-2: the key (outside the run root) belongs to THIS run root (path + chain.json sha), this pack and this
    blind dir, and neither the blind dir nor the key sits inside the run root."""
    if key.get("run_root") != str(run_root.resolve()):
        return "the blind key names another run root"
    if key.get("chain_sha256") != hc.sha256_file(run_root / "chain.json"):
        return "the blind key's chain_sha256 != this run root's chain.json"
    if key.get("pack_sha256") != hc.sha256_file(pack_path):
        return "the blind key's pack_sha256 != the pack"
    if key.get("blind_dir") != str(blind_dir.resolve()):
        return "the blind key names another blind dir"
    if blind_dir.resolve().is_relative_to(run_root.resolve()):
        return "the blind dir lies inside the run root (MAJOR-2)"
    for label, d in (
        ("the blind dir", blind_dir),
        ("the key", key_path),
    ):  # r2 review NIT-2: mirror the builder
        r = d.resolve()
        if r.is_relative_to(run_root.resolve()):
            return f"{label} lies inside the run root (MAJOR-2)"
        if r.is_relative_to(hc.REPO.resolve()):
            return f"{label} lies inside the repository (MAJOR-2)"
    rd = key.get("rater_dirs") or {}
    if set(rd) != set(hc.RATERS):
        return "the blind key names no output dir per rater"
    return None


def score_fresh(
    run_root: Path,
    *,
    blind_dir: Path,
    key_path: Path,
    prereg: Path = hc.PREREG_PATH,
    pack_path: Path = hc.PACK_PATH,
) -> dict[str, Any]:
    """The fresh reading. Floors are ALWAYS evaluated here (bypass_floors=False, a literal)."""
    pins = hc.read_pins(prereg)
    refusal = hc.triple_refusal(pins) or hc.prereg_tag_refusal()
    if refusal:
        raise Refused(refusal)
    if hc.sha256_file(pack_path) != pins.get("pack_sha256"):
        raise Refused("the pack's sha256 != the PREREG pin")
    chain = hc.read_chain(run_root)
    refusal = hc.chain_refusal(chain)
    if refusal:
        raise Refused(refusal)
    pack = _load_json(pack_path)
    try:  # MAJOR-1: the answered set per pass == the pinned stratum set (content refusals: re-run roots only)
        dropped, coverage = hc.coverage(hc.load_answers(run_root), pack, chain)
    except ValueError as exc:
        raise Refused(str(exc)) from None
    ans = hc.drop_paths(hc.load_answers(run_root), dropped)
    doc_of = {f["path"]: f["doc_id"] for f in pack["figures"]}
    h1_paths = [
        f["path"] for f in pack["figures"] if "H1" in f["strata"] and f["path"] not in dropped
    ]
    h1 = hc.scored_h1(ans["h1_r1"], ans["h1_r2"], h1_paths)
    kept, _dropped = hc.apply_doc_cap(hc.g_candidates(h1, ans["h2"], doc_of))
    blind = Path(blind_dir)
    key = _load_json(Path(key_path))
    refusal = key_refusal(key, run_root, blind, pack_path, Path(key_path))
    if refusal:
        raise Refused(refusal)
    key_items: dict[str, dict[str, Any]] = key["items"]
    # the key must carry exactly the scored selection the shared rules compute (the builder and the scorer agree)
    want_h1 = {(p, rep) for p, (rep, _a) in h1.items()}
    got_h1 = {(it["path"], it["replicate"]) for it in key_items.values() if it["role"] == "H1"}
    want_h2 = {c["path"] for c in kept if c["stratum"] == "H2"}
    got_h2 = {it["path"] for it in key_items.values() if it["role"] == "H2"}
    if want_h1 != got_h1 or want_h2 != got_h2:
        raise Refused("the blind key's H1 / H2 selection != the pre-registered selection")
    # (iv) every rated text is the text the leg recorded
    for it in key_items.values():
        text = (blind / "texts" / f"{it['id']}.txt").read_text(encoding="utf-8")
        if hc.sha256_text(text) != it["text_sha256"]:
            raise Refused("a blind text's sha256 != the key's rater_text_sha256")
        if it["role"] in ("H1", "H2", "EFFECT"):
            src = ans[it["pass"]].get(it["path"]) or {}
            if src.get("rater_text_sha256") != it["text_sha256"]:
                raise Refused("a blind text's sha256 != the leg's rater_text_sha256")
    ratings = load_ratings([blind / key["rater_dirs"][r] for r in hc.RATERS], set(key_items))
    validity = rater_validity(key_items, ratings)
    cls = {i: item_class(ratings["A"][i], ratings["B"][i]) for i in key_items}
    by_path_role = {(it["path"], it["role"]): i for i, it in key_items.items()}
    kept_paths = {c["path"] for c in kept}

    def build(path: str, a: Mapping[str, Any], stratum: str) -> Item:
        gr = hc.guard_refused(a)
        budget = hc.recorded_budget(a)
        if gr is None or budget is None:
            raise Refused("a scored answer carries no recorded disposition or budget (3f (v))")
        body, mapping = _parity(run_root, a)
        return {
            "doc": doc_of[path],
            "stratum": stratum,
            "guard_refused": gr,
            "budget": budget,
            "approve": mapping["verdict"] == "approve",
            "apriori_block": _apriori_block(body, mapping),
            "reasons": list(mapping.get("reasons") or []),
            "decision": (a.get("record") or {}).get("decision"),
            "chars": (a.get("record") or {}).get("first", {}).get("chars"),
        }

    L: list[Item] = []
    G: list[Item] = []
    excluded = collections.Counter()
    for p, (_rep, a) in sorted(h1.items()):
        it = build(p, a, "H1")
        c = cls[by_path_role[(p, "H1")]]
        excluded[("H1", c)] += 1
        if c == "LOOP":
            L.append(it)
        elif c == "GOOD" and p in kept_paths:
            G.append(it)
    for p in sorted(want_h2):
        it = build(p, ans["h2"][p], "H2")
        c = cls[by_path_role[(p, "H2")]]
        excluded[("H2", c)] += 1
        if c == "GOOD":
            G.append(it)
    reading = verdict(L, G, lambda r: r["approve"], bypass_floors=False, validity=validity)
    report = _report_only(run_root, ans, h1, want_h2, L, G, key_items, cls)
    return {
        "mode": "fresh",
        "floors_bypassed": reading["floors_bypassed"],
        "verdict": reading["verdict"],
        "reading": reading,
        "coverage": coverage,
        "rerun_of_n": len(chain.get("rerun_of") or []),
        "labels_by_stratum_class": {f"{s}:{c}": n for (s, c), n in sorted(excluded.items())},
        "controls_report_only": {
            "A1_apriori_approves_L": sum(1 for r in L if not r["apriori_block"]),
            "A1_apriori_blocks_G": sum(1 for r in G if r["apriori_block"]),
        },
        "report_only": report,
        "pins": pins,
    }


def _report_only(
    run_root: Path,
    ans: Mapping[str, Mapping[str, Mapping[str, Any]]],
    h1: Mapping[str, tuple[str, Mapping[str, Any]]],
    h2_kept: set[str],
    L: Sequence[Item],
    G: Sequence[Item],
    key_items: Mapping[str, Mapping[str, Any]],
    cls: Mapping[str, str],
) -> dict[str, Any]:
    """3e REPORT-ONLY rows (never a bar): dispositions, block reasons by arm, the effect arm, the stop-answer census,
    the H1 / H2 length distributions. Counts only."""
    eff = ans["effect"]
    gained = []
    eff_finish = collections.Counter()
    eff_verdict = collections.Counter()
    eff_screen = collections.Counter()
    for p, (_rep, a) in h1.items():
        e = eff.get(p)
        if e is None:
            continue
        eff_finish[str(e.get("finish_reason"))] += 1
        rec = e.get("record") or {}
        eff_verdict[str((rec.get("analyzer") or {}).get("verdict"))] += 1
        eff_screen[str(rec.get("screen"))] += 1
        ec, sc = (
            (rec.get("first") or {}).get("chars"),
            ((a.get("record") or {}).get("first") or {}).get("chars"),
        )
        if isinstance(ec, int) and isinstance(sc, int):
            gained.append(ec - sc)
    eff_cls = collections.Counter(cls[i] for i, it in key_items.items() if it["role"] == "EFFECT")
    stop = collections.Counter()
    for role, rows in ans.items():
        for a in rows.values():
            m = (a.get("record") or {}).get("analyzer") or {}
            if (
                a.get("finish_reason") == "stop"
                and int(m.get("n_tokens") or 0) >= hc.STOP_CENSUS_MIN_TOKENS
            ):
                stop[f"{role}:{m.get('verdict')}"] += 1
    return {
        "L_by_disposition": dict(collections.Counter(str(r["decision"]) for r in L)),
        "G_by_disposition": dict(collections.Counter(str(r["decision"]) for r in G)),
        "block_reasons_by_arm": {
            "L": dict(
                collections.Counter(
                    x.split(":", 1)[0] for r in L if not r["approve"] for x in r["reasons"]
                )
            ),
            "G": dict(
                collections.Counter(
                    x.split(":", 1)[0] for r in G if not r["approve"] for x in r["reasons"]
                )
            ),
        },
        "effect": {
            "finish_reason": dict(eff_finish),
            "analyzer_verdict": dict(eff_verdict),
            "screen": dict(eff_screen),
            "chars_gained_over_scored": _dist(gained),
            "labels": dict(eff_cls),
        },
        "stop_census_ge_160_tokens": dict(stop),
        "length_chars": {
            "H1_scored": _dist(
                [
                    c
                    for _p, (_r, a) in h1.items()
                    if isinstance(
                        c := ((a.get("record") or {}).get("first") or {}).get("chars"), int
                    )
                ]
            ),
            "H2_kept": _dist(
                [
                    c
                    for p in h2_kept
                    if isinstance(
                        c := ((ans["h2"][p].get("record") or {}).get("first") or {}).get("chars"),
                        int,
                    )
                ]
            ),
        },
        "run_root": str(run_root),
    }


def fresh_text(result: Mapping[str, Any]) -> list[str]:
    r = result["reading"]
    out = [
        f"OI-608 (d) FRESH reading — floors_bypassed={str(result['floors_bypassed']).lower()}",
        f"  {r['line']}",
        f"  rater validity: {json.dumps(r['validity'], sort_keys=True)}",
        f"  labels by stratum/class: {json.dumps(result['labels_by_stratum_class'], sort_keys=True)}",
        f"  A1 a-priori (report-only): {json.dumps(result['controls_report_only'], sort_keys=True)}",
        # r2 review NIT-3 / MINOR-2: the coverage and the dropped count beside n, in the TEXT reading of record
        f"  coverage: content_refused_dropped={result['coverage']['content_refused_dropped']} "
        f"rerun_of_n={result['rerun_of_n']} per_pass={json.dumps(result['coverage']['per_pass'], sort_keys=True)}",
        f"  report-only: {json.dumps({k: v for k, v in result['report_only'].items() if k != 'run_root'}, sort_keys=True)}",
        f"VERDICT: {result['verdict']}",
    ]
    return out


# ===================================================================================================== CLI


def build_parser() -> argparse.ArgumentParser:
    """The CLI. It carries NO option that bypasses step (1) (F33): the bypass is the self-test's own argument."""
    ap = argparse.ArgumentParser(prog="oi608-score-heldout", description=__doc__)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run-root", help="the L-608 leg's run root (the FRESH reading)")
    ap.add_argument(
        "--blind-dir",
        default=None,
        help="--run-root only: the random-named blind dir build_blind printed (outside the run root)",
    )
    ap.add_argument(
        "--key",
        default=None,
        help="--run-root only: the blind key path build_blind printed (outside the run root)",
    )
    mode.add_argument(
        "--self-test",
        action="store_true",
        help="the frozen session-122 rows (committed fixture) + the synthetic (d) cases; floors bypassed where labelled",
    )
    ap.add_argument(
        "--fixture", default=str(FIXTURE), help="--self-test only: the id-free frozen fixture"
    )
    ap.add_argument("--out-json", default=None)
    ap.add_argument("--out-text", default=None)
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.self_test and (args.blind_dir or args.key):
        ap.error("--blind-dir / --key are --run-root options")
    if args.run_root and not (args.blind_dir and args.key):
        ap.error("--run-root needs --blind-dir and --key (MAJOR-2: both live outside the run root)")
    if args.self_test:
        # r4 branch review MINOR-1: the fixture the self-test reads must be the one the PREREG pins
        refusal = fixture_refusal(Path(args.fixture))
        if refusal:
            print(f"REFUSE: {refusal}", file=sys.stderr)
            return 3
        lines, keyed = self_test(_load_json(Path(args.fixture))["rows"])
        payload: dict[str, Any] = {
            "mode": "self-test",
            "floors_bypassed": any(k["floors_bypassed"] for k in keyed),
            "rows": keyed,
        }
    else:
        if args.fixture != str(FIXTURE):
            ap.error("--fixture is a --self-test option")
        try:
            payload = score_fresh(
                Path(args.run_root), blind_dir=Path(args.blind_dir), key_path=Path(args.key)
            )
        except Refused as exc:
            print(f"REFUSE: {exc}", file=sys.stderr)
            return 3
        lines = fresh_text(payload)
    text = "\n".join(lines) + "\n"
    if args.out_text:
        Path(args.out_text).write_text(text, encoding="utf-8")
    if args.out_json:
        Path(args.out_json).write_text(
            json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
