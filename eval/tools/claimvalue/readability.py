"""Lane CV — the pin-time READABILITY / REACHABILITY script and the pre-registered rule (PLAN rev 1.2 §D.1-§D.3). Pure.

A GRADED UNIT (one (question, arm) after grading + capture) is a mapping::

    {"qid", "arm", "completeness": {"P1": float, ...}, "harm": int (contradicted facts + unsupported statements),
     "exposure": {"I1": bool, "I2": bool, "I3": bool, "I4": bool (OFFERED level — did THAT input reach the answer side
     on this unit: rows offered / a page offered / a kg-only chunk selected / a callout rendered), "I1_cited": bool,
     "I2_cited": bool, "I3_cited": bool (CITED level, D4 / A1-R2, written by kit.exposure INSIDE ``exposure``: a fact
     row / a page / a kg-only chunk AS A PASSAGE resolved from the answer's [n] markers; a missing cited key is a miss —
     one-way conservative)}, "path": "point"|"synthesis", "oracle_survived": bool|None, "callouts": int,
     "truncated": bool | None (None = the shipped attempt's finish_reason was not captured),
     "kg_only_passage_cited": int | None (kg-only chunks cited as passages — the I3 reach measure),
     "kg_only_cited": int (DIAGNOSTIC only: also counts a cited fact row's provenance chunk)}

MODES. ``pilot`` / ``repilot`` compute INSTRUMENT lines only — R0 (ORACLE vs BASE), R1 (each known-worse vs its ON arm),
R2-R5, sizes, exposure, survival, the callout band, sigma_diff. An INPUT-EFFECT contrast (ROWS-OFF / PAGES-OFF / KG-ON /
TENS-ON against its reference) is REFUSED in those modes by construction (Fable r1 MAJOR 4, controller ruling). ``main``
computes the rule of §D.3 and requires the PREREG-cv tag name.
"""

from __future__ import annotations

import math
import random
import statistics
from collections.abc import Mapping, Sequence
from typing import Any

INPUT_EFFECT = {
    "I1": ("BASE", "ROWS-OFF"),
    "I2": ("BASE", "PAGES-OFF"),
    "I3": ("KG-ON", "BASE"),
    "I4": ("TENS-ON", "BASE-T"),
}
#: OI-499 (R-133-14): the EQUAL-WEIGHT KG arm (w_provisional 1.0) read beside I3 by the same rule — a COMPARISON line,
#: deliberately NOT a member of INPUT_EFFECT (the verdict family the fold's refusal table and the per-input alpha count).
COMPARISON_EFFECT = {"I3-EW": ("KG-ON-EW", "BASE")}
KNOWN_WORSE = {
    "I1": ("ROWS-KW-a", "ROWS-KW-b"),
    "I2": ("PAGES-KW",),
    "I3": ("KG-KW",),
    "I4": ("TENS-KW",),
}
KW_REFERENCE = {"I1": "BASE", "I2": "BASE", "I3": "KG-ON", "I4": "TENS-ON"}
EXPOSED_FLOOR = 15
SURVIVAL_MIN = 0.90
TRUNC_MAX = 0.05
BAND = (1, 6)
S2_MAX = 0.5  # PLAN §A.5 S2: BEST-1 P1 completeness <= 0.5 ...
S2_SHARE = 0.80  # ... on >= 80 % of pilot questions


class Refused(RuntimeError):
    pass


# ------------------------------------------------------------------------------------------------ statistics


def paired(units: Sequence[Mapping[str, Any]], a: str, b: str, key: Any) -> list[float]:
    """Per-question differences key(unit_a) - key(unit_b) over questions both arms hold (key returns None = skip)."""
    ua = {u["qid"]: u for u in units if u["arm"] == a}
    ub = {u["qid"]: u for u in units if u["arm"] == b}
    out = []
    for q in sorted(set(ua) & set(ub)):
        x, y = key(ua[q]), key(ub[q])
        if x is not None and y is not None:
            out.append(float(x) - float(y))
    return out


def perm_p(
    diffs: Sequence[float], *, one_sided: bool, draws: int = 10_000, seed: int = 116
) -> float:
    """Paired sign-flip permutation p for mean(diffs) (> 0 when one-sided)."""
    if not diffs:
        return 1.0
    obs = statistics.fmean(diffs)
    r = random.Random(seed)
    hit = 0
    for _ in range(draws):
        m = statistics.fmean(d if r.random() < 0.5 else -d for d in diffs)
        hit += (m >= obs) if one_sided else (abs(m) >= abs(obs) - 1e-12)
    return (hit + 1) / (draws + 1)


def boot_ci(
    diffs: Sequence[float], *, level: float = 0.95, draws: int = 10_000, seed: int = 116
) -> tuple[float, float]:
    if not diffs:
        return (math.nan, math.nan)
    r = random.Random(seed)
    n = len(diffs)
    ms = sorted(statistics.fmean(diffs[r.randrange(n)] for _ in range(n)) for _ in range(draws))
    lo = ms[int((1 - level) / 2 * draws)]
    hi = ms[min(draws - 1, int((1 + level) / 2 * draws))]
    return (lo, hi)


def upper_one_sided(diffs: Sequence[float], *, draws: int = 10_000, seed: int = 116) -> float:
    return boot_ci(diffs, level=0.90, draws=draws, seed=seed)[1]  # the 95 % one-sided upper bound


def sign_p(diffs: Sequence[float], *, one_sided: bool) -> float:
    plus = sum(1 for d in diffs if d > 0)
    minus = sum(1 for d in diffs if d < 0)
    n = plus + minus
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(plus, n + 1)) / 2**n
    if one_sided:
        return tail
    lo = sum(math.comb(n, k) for k in range(0, plus + 1)) / 2**n
    return min(1.0, 2 * min(tail, lo))


def power_one_sided(
    n_exposed: int, *, effect: float = 0.5, noise: float = 0.10, alpha: float = 0.05
) -> float:
    """Power of the one-sided sign test on ``n_exposed`` pairs when the known-worse harms ``effect`` of them on top of a
    symmetric ``noise`` discordance (the PLAN D.2 R1 statement)."""
    dt = min(1.0, noise + effect)
    pp = (noise / 2 + effect) / dt if dt else 0.5
    tot = 0.0
    for d in range(n_exposed + 1):
        pd = math.comb(n_exposed, d) * dt**d * (1 - dt) ** (n_exposed - d)
        crit = next(
            (
                x
                for x in range((d + 1) // 2, d + 1)
                if sum(math.comb(d, k) for k in range(x, d + 1)) / 2**d < alpha
            ),
            d + 1,
        )
        tot += pd * sum(math.comb(d, x) * pp**x * (1 - pp) ** (d - x) for x in range(crit, d + 1))
    return tot


def _exp(u: Mapping[str, Any], inp: str) -> bool:
    return bool((u.get("exposure") or {}).get(inp))


def _exp_cited(u: Mapping[str, Any], inp: str) -> bool:
    """The exposure predicate the R1 known-worse lines read.

    OI-537 D4: for I1 (fact rows) and I2 (entity pages) the predicate is the CITED-level
    one — "a page / row cited", deterministic — because the harm line moves only on units
    that cite the perturbed block (the pilot's offered predicate cited pages on 1 of 26).
    A1-R2 (Fable r1 MAJOR-1): I3 is the cited-level ``I3_cited`` — a kg-only chunk cited AS A
    PASSAGE — the ONE I3 predicate, read by the R1 line and the input-effect line alike (the
    offered ``I3`` = a kg-only chunk selected stays a diagnostic). I4 stays rendered-callouts.
    A missing cited key is a miss (one-way conservative: the unreadable branch never counts)."""
    exp = u.get("exposure") or {}
    if inp in ("I1", "I2", "I3"):
        return bool(exp.get(f"{inp}_cited"))
    return bool(exp.get(inp))


def _comp(cls: str):
    return lambda u: (u.get("completeness") or {}).get(cls)


# ------------------------------------------------------------------------------------------------ the pin lines


def instrument_lines(
    units: Sequence[Mapping[str, Any]], *, delta: float, cls: str = "P1"
) -> dict[str, Any]:
    """R0-R5 + per-input R1 + sizes / exposure / survival / band / sigma_diff. Never an input-effect contrast."""
    arms = {u["arm"] for u in units}
    out: dict[str, Any] = {"n_questions": len({u["qid"] for u in units}), "arms": sorted(arms)}
    noise = paired(units, "BASE", "NOISE", _comp(cls))
    out["sigma_diff"] = statistics.pstdev(noise) if len(noise) > 1 else None
    out["R5_noise"] = {
        "n": len(noise),
        "p_two_sided": perm_p(noise, one_sided=False),
        "ok": perm_p(noise, one_sided=False) >= 0.05,
    }
    base = [u for u in units if u["arm"] == "BASE"]
    base_c = [c for c in (_comp(cls)(u) for u in base) if c is not None]
    out["R3_headroom"] = {
        "base_mean": statistics.fmean(base_c) if base_c else None,
        "ok": bool(base_c) and statistics.fmean(base_c) <= 1 - delta,
    }
    # r2 MAJOR 1: absent data never passes — any BASE unit without a captured finish_reason makes R4 UNREADABLE (ok None)
    known = [u for u in base if u.get("truncated") is not None]
    missing = len(base) - len(known)
    trunc = sum(1 for u in known if u["truncated"]) / len(known) if known else None
    out["R4_truncation"] = {
        "rate": trunc,
        "missing": missing,
        "ok": None if (not base or missing) else trunc is not None and trunc <= TRUNC_MAX,
    }
    if "ORACLE" in arms:
        orc = [u for u in units if u["arm"] == "ORACLE"]
        surv = [u for u in orc if u.get("oracle_survived") is not None]
        rate = sum(1 for u in surv if u["oracle_survived"]) / len(surv) if surv else 0.0
        ok_q = {u["qid"] for u in surv if u["oracle_survived"]}
        d = paired([u for u in units if u["qid"] in ok_q], "ORACLE", "BASE", _comp(cls))
        gain = statistics.fmean(d) if d else None
        p = perm_p(d, one_sided=True)
        out["R0_positive_control"] = {
            "survival_rate": rate,
            "n": len(d),
            "mean_gain": gain,
            "p_one_sided": p,
            "ok": rate >= SURVIVAL_MIN and gain is not None and gain >= delta and p < 0.05,
        }
    r1: dict[str, Any] = {}
    for inp, kws in KNOWN_WORSE.items():
        ref = KW_REFERENCE[inp]
        rows = []
        for kw in kws:
            if kw not in arms or ref not in arms:
                continue
            exposed = {u["qid"] for u in units if u["arm"] == ref and _exp_cited(u, inp)}
            sub = [u for u in units if u["qid"] in exposed]
            if inp == "I3":
                d = paired(
                    sub, ref, kw, lambda u: u.get("kg_only_passage_cited")
                )  # REACH: kg-only passages cited, ON minus known-worse (A1-R2)
            else:
                d = paired(sub, kw, ref, lambda u: u.get("harm"))  # HARM: known-worse minus ON
            p = sign_p(d, one_sided=True)
            if inp == "I2":
                # r2 MINOR 3 / PLAN D.2: I2 reads "completeness lower OR contradicted higher" — the better of the two
                dc = paired(sub, ref, kw, _comp(cls))  # completeness: ON minus known-worse
                p = min(p, perm_p(dc, one_sided=True) if dc else 1.0)
            rows.append(
                {
                    "arm": kw,
                    "exposed_n": len(d),
                    "power_at_effect_0.5": power_one_sided(len(d)),
                    "p_one_sided": p,
                    "line": {"I3": "reach", "I2": "harm OR completeness"}.get(inp, "harm"),
                    "separates": len(d) >= EXPOSED_FLOOR and p < 0.05,
                    "extend_pilot": len(d) < EXPOSED_FLOOR or power_one_sided(len(d)) < 0.8,
                }
            )
        chosen = next((r for r in rows if r["separates"]), None)
        r1[inp] = {
            "candidates": rows,
            "pinned_known_worse": chosen["arm"] if chosen else None,
            "report_only": chosen is None,
        }
    out["R1_known_worse"] = r1
    pa = {u["qid"]: u.get("path") for u in units if u["arm"] == "BASE"}
    po = {u["qid"]: u.get("path") for u in units if u["arm"] == "PAGES-OFF"}
    out["pages_off_path_switches"] = sum(
        1 for q in set(pa) & set(po) if pa[q] != po[q]
    )  # r2 MINOR 5, beside I2
    tens = [u.get("callouts", 0) for u in units if u["arm"] == "TENS-ON" and _exp(u, "I4")]
    out["callout_band"] = {
        "n": len(tens),
        "median": statistics.median(tens) if tens else None,
        "in_band": bool(tens) and BAND[0] <= statistics.median(tens) <= BAND[1],
    }
    out["exposure"] = {
        inp: sum(1 for u in units if u["arm"] == KW_REFERENCE[inp] and _exp(u, inp))
        for inp in KNOWN_WORSE
    }
    # OI-537 D4 / A1-R2: the cited-level exposure counts — the predicate the R1 lines and the
    # input-effect lines read for I1/I2/I3 (I4: rendered), so a fresh PREREG sees both levels.
    out["exposure_cited"] = {
        inp: sum(1 for u in units if u["arm"] == KW_REFERENCE[inp] and _exp_cited(u, inp))
        for inp in KNOWN_WORSE
    }
    if "BEST-1" in arms:
        out["S2_breadth"] = s2_screen(units, cls=cls)
    return out


def s2_screen(units: Sequence[Mapping[str, Any]], *, cls: str = "P1") -> dict[str, Any]:
    """PLAN §A.5 S2 (pilot only): arm BEST-1 (the single chunk holding the most checklist spans, nothing else) must read
    class completeness <= S2_MAX on >= S2_SHARE of questions — the population's breadth, measured. A population line,
    never an input line; an empty arm never passes."""
    vals = [c for c in (_comp(cls)(u) for u in units if u["arm"] == "BEST-1") if c is not None]
    below = sum(1 for c in vals if c <= S2_MAX)
    share = below / len(vals) if vals else None
    return {
        "n": len(vals),
        "at_or_below": below,
        "share": share,
        "ok": share is not None and share >= S2_SHARE,
    }


def _exp_effect(u: Mapping[str, Any], inp: str) -> bool:
    """The exposure predicate of an INPUT-EFFECT line, read on the ON arm's unit (PREREG-cv §2/§4: n EXPOSED P1 pairs).

    I1 a fact row CITED; I2 a page CITED; I3 / I3-EW a kg-only chunk SELECTED into the context and CITED AS A PASSAGE
    (``exposure.I3_cited``; A1-R2, Fable r1 MAJOR-1 — never ``kg_only_cited``, which also counts a cited fact row's
    provenance chunk); all three are :func:`_exp_cited`, the SAME predicate the R1 lines read. I4 a callout RENDERED.
    A missing key is a miss (one-way conservative: the unreadable branch never counts as exposed)."""
    if inp == "I4":
        return _exp(u, "I4")
    return _exp_cited(u, "I3" if inp == "I3-EW" else inp)


def input_effect(
    units: Sequence[Mapping[str, Any]],
    inp: str,
    *,
    mode: str,
    prereg_tag: str | None,
    cls: str = "P1",
    same_path_only: bool = True,
) -> list[float]:
    """The per-question G for input ``inp`` over EXPOSED pairs only — REFUSED unless mode == 'main' with a PREREG tag
    (r1 MAJOR 4). ``inp`` is a verdict input (INPUT_EFFECT) or the OI-499 comparison line ``I3-EW`` (COMPARISON_EFFECT).

    Session 136 (review A1-M4): every line keeps only the questions whose ON-arm unit the input reached
    (:func:`_exp_effect`); before, I1-I3 averaged G over every P1 unit, diluting it toward 0 by the unexposed share."""
    if mode != "main" or not prereg_tag:
        raise Refused(
            f"input-effect line {inp} refused in mode {mode!r} (pilot / re-pilot read instrument lines only)"
        )
    on, off = {**INPUT_EFFECT, **COMPARISON_EFFECT}[inp]
    exposed = {u["qid"] for u in units if u["arm"] == on and _exp_effect(u, inp)}
    sub = [u for u in units if u["qid"] in exposed]
    if inp == "I4" and same_path_only:
        pa = {u["qid"]: u.get("path") for u in sub if u["arm"] == on}
        pb = {u["qid"]: u.get("path") for u in sub if u["arm"] == off}
        sub = [u for u in sub if pa.get(u["qid"]) == pb.get(u["qid"])]
    return paired(sub, on, off, _comp(cls))


#: PREREG-cv Rev 3 (owner R-136-20, option A): the KEEP line's fixed per-input alpha 0.05 / 4 and BOTH harm lines at
#: the same 0.0125. A Rev 3 caller (the main-mode fold, PREREG-cv section 8 BUILD item (a)) passes both EXPLICITLY.
ALPHA_KEEP_REV3 = 0.0125
ALPHA_HARM_REV3 = 0.0125
#: the Rev 1 / Rev 2 harm alpha (unadjusted 0.05). It stays verdict()'s DEFAULT only so the committed session-136
#: lane-A1 decisiveness / harm sims — which call verdict() without alpha_harm and assert its label at 0.05 — reproduce.
ALPHA_HARM_REV2 = 0.05


def rev3_header() -> str:
    """The keyed alpha line a Rev 3 fold prints on its header (Fable A1R3 r1 MINOR-2)."""
    return f"PREREG-cv Rev 3 alphas: alpha_keep={ALPHA_KEEP_REV3} alpha_harm={ALPHA_HARM_REV3}"


def require_rev3(v: Mapping[str, Any]) -> Mapping[str, Any]:
    """Refuse a verdict() line not computed at the Rev 3 alphas (the 0.05 default is the superseded Rev 2 value). The
    main-mode fold (PREREG-cv section 8 BUILD item (a)) passes EVERY line it writes through this guard."""
    if v.get("alpha_harm") != ALPHA_HARM_REV3 or v.get("alpha_keep") != ALPHA_KEEP_REV3:
        raise Refused(
            f"verdict line at alpha_keep={v.get('alpha_keep')} alpha_harm={v.get('alpha_harm')}; PREREG-cv Rev 3 "
            f"registers {ALPHA_KEEP_REV3} / {ALPHA_HARM_REV3}"
        )
    return v


def verdict(
    g: Sequence[float],
    harm_on_minus_off: Sequence[float],
    noise: Sequence[float],
    *,
    delta: float,
    alpha_keep: float,
    alpha_harm: float = ALPHA_HARM_REV2,
) -> dict[str, Any]:
    """PLAN §D.3, P1: CUT-HARM (mean-harm OR count-harm line at ``alpha_harm``) > KEEP (fixed alpha_keep, CI lower > 0,
    beats |noise mean|) > CUT (upper bound < delta) > INCONCLUSIVE. PREREG-cv Rev 3 registers alpha_harm =
    ALPHA_HARM_REV3 (0.0125); the 0.05 default is the superseded Rev 2 value (see ALPHA_HARM_REV2)."""
    mean = statistics.fmean(g) if g else math.nan
    lo, hi = boot_ci(g)
    p_harm_mean = perm_p([-x for x in g], one_sided=True)
    p_harm_count = sign_p(harm_on_minus_off, one_sided=True)
    p_keep = perm_p(g, one_sided=True)
    noise_abs = abs(statistics.fmean(noise)) if noise else 0.0
    if (g and mean < 0 and p_harm_mean < alpha_harm) or p_harm_count < alpha_harm:
        v = "CUT-HARM"
    elif g and mean > 0 and p_keep < alpha_keep and lo > 0 and mean > noise_abs:
        v = "KEEP"
    elif g and upper_one_sided(g) < delta:
        v = "CUT"
    else:
        v = "INCONCLUSIVE"
    return {
        "verdict": v,
        "n": len(g),
        "mean": mean,
        "ci95": (lo, hi),
        "p_keep": p_keep,
        "p_harm_mean": p_harm_mean,
        "p_harm_count": p_harm_count,
        "noise_abs_mean": noise_abs,
        "alpha_keep": alpha_keep,
        "alpha_harm": alpha_harm,
    }
