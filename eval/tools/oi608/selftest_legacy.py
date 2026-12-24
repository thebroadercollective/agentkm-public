"""OI-608 (d) self-test — the SUPERSEDED planning readings, made permanent (plan OI608WIRE 3f, r4).

The plan's (c) / (d) probes were run under rules that the r2 -> r4 folds REPLACED; 3f requires the scorer's self-test to
reproduce their rows so the committed history and the shipped scorer cannot silently disagree:

  * probes/p04_controls_on_tuning.out — the analyzer / C0 / C2 / A1 rows verbatim; r1's "C1 dd|drift gate" row printed
    under the label "C1-r1 (dd|drift, superseded, report-only)" (never used in a verdict);
  * probes/r2_c1_and_verdict_rule.out — the r2 RULE's four verdict cases verbatim; its "C1(safe_for_canon)" count printed
    under the PROXY label (r3 MINOR-1: it is detect_degenerate over the stored full body, not the gate);
  * probes/r3_verdict_rule_v3.out — every row of sections (1)-(4) verbatim.

Every line produced here is prefixed ``LEGACY| `` by the caller: these rules have NO step (1) (floors were never evaluated
by them) and are NEVER used to score the fresh set. The code below is the probes' code, adapted only to read the
committed id-free fixture (``dd`` / ``drift`` / the two features at the top level of each row).
"""

from __future__ import annotations

import collections
from collections.abc import Callable
from typing import Any

Item = dict[str, Any]


def _allow_L(n: int) -> int:
    return max(1, n // 20)


def _allow_G(n: int) -> int:
    return max(1, n // 10)


# ===================================================================================================== p04


def p04_lines(L: list[Item], G: list[Item]) -> list[str]:
    arms: dict[str, Callable[[Item], bool]] = {
        "analyzer(shipped)": lambda r: r["verdict"] == "approve",
        "C0 approve-all": lambda r: True,
        "C1-r1 (dd|drift, superseded, report-only)": lambda r: not (r["dd"] or r["drift"]),
        "C2 block-all": lambda r: False,
    }
    out = [
        f"frozen cut set: loops n_L={len(L)}  goods n_G={len(G)}  allow_L={_allow_L(len(L))}  allow_G={_allow_G(len(G))}"
    ]
    for name, approves in arms.items():
        la = sum(1 for r in L if approves(r))
        gb = sum(1 for r in G if not approves(r))
        bl = "PASS" if la <= _allow_L(len(L)) else "FAIL"
        bg = "PASS" if gb <= _allow_G(len(G)) else "FAIL"
        out.append(
            f"  {name:22s} loops approved {la:2d}/{len(L)} -> B-L {bl} | goods blocked {gb:2d}/{len(G)} -> B-G {bg}"
        )

    def apriori_block(r: Item) -> bool:
        if r["verdict"] == "block":
            return True
        p = r.get("run_step_pred")
        return p is not None and p >= 0.50 and bool(r.get("irregular_numbers_exempt"))

    la = sum(1 for r in L if not apriori_block(r))
    gb = sum(1 for r in G if apriori_block(r))
    out.append(
        f"  analyzer(a-priori 0.50) loops approved {la}/{len(L)} | goods blocked {gb}/{len(G)} "
        "(report-only: the revision's effect)"
    )
    return out


# ===================================================================================================== r2 rule


def _r2_verdict(L: list[Item], G: list[Item], an: Callable[[Item], bool]) -> str:
    def c1(r: Item) -> bool:
        return not r["dd"]

    la = sum(1 for r in L if an(r))
    gb = sum(1 for r in G if not an(r))
    c1la = sum(1 for r in L if c1(r))
    n_gate = c1la
    bl = la <= _allow_L(len(L))
    bg = gb <= _allow_G(len(G))
    c1_fails_bl = c1la > _allow_L(len(L))
    if not (bl and bg):
        v = "FAIL"
    elif not c1_fails_bl:
        v = "INCONCLUSIVE-NONDISCRIMINATING"
    else:
        v = "PASS"
    return (
        f"n_L={len(L)} n(L_gate)={n_gate} allow_L={_allow_L(len(L))} analyzer approves {la} | C1 approves {c1la}"
        f" (C1 {'FAILS' if c1_fails_bl else 'PASSES'} B-L) | n_G={len(G)} blocks {gb} -> {v}"
    )


def r2_lines(L: list[Item], G: list[Item]) -> list[str]:
    def shipped(r: Item) -> bool:
        return r["verdict"] == "approve"

    out = [
        "frozen loops: C1-proxy (dd over the stored full body) approves "
        f"{sum(1 for r in L if not r['dd'])} / {len(L)} | r1's C1(dd|drift) approves "
        f"{sum(1 for r in L if not (r['dd'] or r['drift']))} / {len(L)} | goods: C1 blocks "
        f"{sum(1 for r in G if r['dd'])} / {len(G)}",
        "[frozen, shipped analyzer]       " + _r2_verdict(L, G, shipped),
        "[frozen, known-worse approve-all] " + _r2_verdict(L, G, lambda r: True),
    ]
    synth = [{"verdict": "block", "dd": True, "drift": False} for _ in range(12)]
    out.append(
        "[synthetic: every loop dd-caught, analyzer blocks all] " + _r2_verdict(synth, G, shipped)
    )
    mix = synth[:6] + [{"verdict": "block", "dd": False, "drift": False} for _ in range(6)]
    out.append(
        "[synthetic: 6 dd-caught + 6 guard-passing loops, analyzer blocks all] "
        + _r2_verdict(mix, G, shipped)
    )
    return out


# ===================================================================================================== r3 rule

_R3_GATE_FLOOR = 12


def _r3_verdict(
    L: list[Item],
    G: list[Item],
    an: Callable[[Item], bool],
    c1: Callable[[Item], bool] | None = None,
    scoped: bool = True,
    c3_required: bool = True,
) -> str:
    def c1_asran(r: Item) -> bool:
        return not r["guard_refused"]

    def c3(r: Item) -> bool:
        return r["budget"] != 2048

    c1f = c1 or c1_asran
    gate = [r for r in L if c1f(r)]
    n_gate = len(gate)
    la = sum(1 for r in L if an(r))
    la_gate = sum(1 for r in gate if an(r))
    gb = sum(1 for r in G if not an(r))
    c1_fails_bl = sum(1 for r in L if c1f(r)) > _allow_L(len(L))
    c3_fails_bg = sum(1 for r in G if not c3(r)) > _allow_G(len(G))
    n_g2048 = sum(1 for r in G if r["budget"] == 2048)
    bl = la <= _allow_L(len(L))
    bg = gb <= _allow_G(len(G))
    if not (bl and bg):
        v = "FAIL"
    elif not c1_fails_bl:
        v = "INCONCLUSIVE-NONDISCRIMINATING (L-side: C1 passes B-L)"
    elif c3_required and not c3_fails_bg:
        v = "INCONCLUSIVE-NONDISCRIMINATING (G-side: C3 passes B-G)"
    elif scoped and n_gate < _R3_GATE_FLOOR and la_gate > 0:
        v = "FAIL (scoped zero-approval on L_gate, B-L(all) fallback)"
    else:
        v = "PASS"
    pop = "B-L(gate)" if n_gate >= _R3_GATE_FLOOR else "B-L(all)"
    return (
        f"{pop} n_L={len(L)} n(L_gate)={n_gate} allow_L={_allow_L(len(L))} an.approves {la} (on L_gate {la_gate}) | "
        f"C1 {'FAILS' if c1_fails_bl else 'PASSES'} B-L | n_G={len(G)} n(G at 2,048)={n_g2048} an.blocks {gb} "
        f"allow_G={_allow_G(len(G))} | C3 {'FAILS' if c3_fails_bg else 'PASSES'} B-G -> {v}"
    )


def r3_lines(cut: list[Item]) -> list[str]:
    for r in cut:
        r["budget"] = 2048
        r["guard_refused"] = False
    L = [r for r in cut if r["label"] == "bad"]
    G = [r for r in cut if r["label"] == "good"]

    def shipped(r: Item) -> bool:
        return r["verdict"] == "approve"

    def c1_proxy(r: Item) -> bool:
        return not r["dd"]

    def c1_asran(r: Item) -> bool:
        return not r["guard_refused"]

    def c3(r: Item) -> bool:
        return r["budget"] != 2048

    kinds = dict(
        sorted(
            collections.Counter((r["body_kind"], r["label"], bool(r["dd"])) for r in cut).items(),
            key=str,
        )
    )
    out = [
        "== (1) MINOR-1: the frozen C1 figure, labelled",
        f"  by (body_kind, label, base.dd): {kinds}",
        f"  C1-proxy (dd over the stored full body) approves {sum(map(c1_proxy, L))}/{len(L)} loops, blocks "
        f"{sum(not c1_proxy(r) for r in G)}/{len(G)} goods",
        f"  C1-as-ran (the gate as it ran) approves {sum(map(c1_asran, L))}/{len(L)} loops; the dd-flagged loops are "
        f"{sorted(collections.Counter(r['body_kind'] for r in L if r['dd']).items())} (unparsed: the gate never saw them)",
        "  MINOR-4 (c): L_gate approvals, shipped analyzer vs approve-all — "
        f"proxy L_gate {sum(1 for r in L if c1_proxy(r) and shipped(r))}/{sum(map(c1_proxy, L))} vs "
        f"{sum(map(c1_proxy, L))}/{sum(map(c1_proxy, L))}; "
        f"as-ran L_gate {sum(1 for r in L if c1_asran(r) and shipped(r))}/{sum(map(c1_asran, L))} vs "
        f"{sum(map(c1_asran, L))}/{sum(map(c1_asran, L))}",
        f"  MINOR-3 (c): C3 blocks {sum(not c3(r) for r in G)} / {len(G)} goods; approves {sum(map(c3, L))} / {len(L)} "
        f"loops; n(G at 2,048) = {sum(r['budget'] == 2048 for r in G)}",
        "== (2) the r3 verdict rule on the frozen set",
        "  [frozen, shipped, C1-as-ran]    " + _r3_verdict(L, G, shipped),
        "  [frozen, shipped, C1-proxy]     " + _r3_verdict(L, G, shipped, c1=c1_proxy),
        "  [frozen, approve-all]           " + _r3_verdict(L, G, lambda r: True),
        "  [frozen, block-all]             " + _r3_verdict(L, G, lambda r: False),
        "  [frozen, C3 as 'the analyzer']  " + _r3_verdict(L, G, c3),
    ]

    def mk(n: int, refused: bool, budget: int = 2048, ap: bool = False) -> list[Item]:
        return [
            {"guard_refused": refused, "budget": budget, "ap": ap, "dd": refused} for _ in range(n)
        ]

    def apf(r: Item) -> bool:
        return r["ap"]

    G_h1 = mk(19, False, ap=True)
    mix1 = mk(6, True) + mk(5, False) + mk(1, False, ap=True)
    out += [
        "== (3) synthetic (d) cases — L side",
        "  [12 loops all guard-refused, an. blocks all]         "
        + _r3_verdict(mk(12, True), G_h1, apf),
        "  [6 refused + 6 guard-passing, an. blocks all]        "
        + _r3_verdict(mk(6, True) + mk(6, False), G_h1, apf),
        "  [6 + 6, an. approves ONE guard-passing] r2 rule      "
        + _r3_verdict(mix1, G_h1, apf, scoped=False),
        "  [6 + 6, an. approves ONE guard-passing] r3 rule      " + _r3_verdict(mix1, G_h1, apf),
        "  [12 guard-passing (B-L(gate)), an. approves ONE]     "
        + _r3_verdict(mk(11, False) + mk(1, False, ap=True), G_h1, apf),
    ]
    Lf = mk(6, True) + mk(6, False)
    G_allH2 = mk(20, False, budget=1024, ap=True)
    G_3H1 = mk(17, False, budget=1024, ap=True) + mk(3, False, budget=2048, ap=True)
    out += [
        "== (4) synthetic (d) cases — G side (12 loops, 6 guard-passing; 20 goods)",
        "  [goods all H2@1024, C3 as 'the analyzer'] r2 rule    "
        + _r3_verdict(Lf, G_allH2, c3, c3_required=False),
        "  [goods all H2@1024, C3 as 'the analyzer'] r3 rule    " + _r3_verdict(Lf, G_allH2, c3),
        "  [goods all H2@1024, genuine an. approves all goods]  " + _r3_verdict(Lf, G_allH2, apf),
        "  [17 H2 + 3 H1 goods, C3 as 'the analyzer']           " + _r3_verdict(Lf, G_3H1, c3),
        "  [17 H2 + 3 H1 goods, genuine an. approves all goods] " + _r3_verdict(Lf, G_3H1, apf),
    ]
    return out
