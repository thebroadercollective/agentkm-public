"""OCRCARD r3 — the PRE-REGISTERED descriptive TABLE and the MEASUREMENT-VALIDITY rule of the OI-646 survey (session 130,
lane OCRCARD2; owner rulings R-130-4 + R-130-10). Pure; numpy + math only; no model call, no database.

R-130-10 ("Any real gap"): the per-language and pooled wrong-claim rates in BOTH bands, with confidence intervals, carry NO
PASS/FAIL word on the gap — the owner judges the table. What this module still registers is whether the TABLE IS VALID TO
SHOW (the card's verdict):

  PASS (= READING)    the judge passed every fitness gate AND the reported pooled estimates are repeatable: the table is
                      shown to the owner as a reading.
  FAIL (= JUDGE UNFIT) the judge failed a fitness gate (it misses planted errors, or invents misreads on exact text, or its
                      two independent raters disagree beyond tolerance): no rate is shown as a reading.
  NO READING          the judge is fit but the SAMPLE cannot carry the table: too few verifiable claims / documents, more
                      than half the claims UNVERIFIABLE (legibility), or the measured-judge re-simulation says a fresh
                      sitting would not reproduce the pooled numbers within tolerance.

Inputs. A band is a list of PAGES ``(doc_id, n_incorrect, n_verifiable, n_graded)`` of ADJUDICATED labels (UNVERIFIABLE is in
n_graded, not in n_verifiable). The judge controls: planted corruptions of real claims (truth INCORRECT) and the native
text-layer pages' claims (transcription exact by construction).

THE TABLE (per row = one language, or the pooled row):
  page fraction f = n_incorrect / n_verifiable (a page with n_verifiable = 0 leaves the row, counted); band rate = the mean of
  f over the band's pages; gap = rate(low) - rate(high); 95 % intervals = 2.5 / 97.5 percentiles of a DOCUMENT-cluster
  bootstrap (B draws, seeded); a band with fewer than MIN_DOCS documents prints its rate with NO interval ("not
  estimable") — a 1- or 2-document bootstrap is degenerate. Every row prints its n (pages, documents, verifiable claims). Report-only beside it: the
  judge-corrected rates (Rogan-Gladen with the measured sensitivity and 1 - native INCORRECT share), the UNVERIFIABLE shares,
  the row's own planted sensitivity with its n and the ``row_fitness`` annotation.

THE VALIDITY RULE (``card_verdict``), stated once, in order:
  0 LEGIBILITY     either pooled band's UNVERIFIABLE share > MAX_UNVERIFIABLE (the judge cannot read the pages: a
                   presentation / tiling problem, not a judge-model one).                                  -> NO READING
  1 JUDGE FITNESS  INCORRECT share of the VERIFIABLE planted items >= SENS_FLOOR; planted UNVERIFIABLE share minus the
                   genuine items' UNVERIFIABLE share <= PLANTED_U_EXCESS_MAX (a judge may not dodge corrupted items);
                   the one-digit (DIGIT-kind) planted items' own INCORRECT share >= DIGIT_FLOOR when >= DIGIT_MIN_VERIFIABLE
                   of them are verifiable (fewer -> NO READING at step 2: the control cannot certify the critical kind);
                   native TRANSCRIPTION-kind share <= NATIVE_T_CEIL (a gross-error guard); rater-A-only vs rater-B-only
                   pooled cells each within TAU_AB (single-rater reproducibility, measured).       any miss -> FAIL
  2 SIZE           each pooled band >= MIN_DOCS documents and >= MIN_VERIFIABLE verifiable claims; >= DIGIT_MIN_VERIFIABLE
                   verifiable DIGIT-kind planted items.                                                     -> NO READING
  3 REPEATABILITY  P_rep_hat >= P_REP_FLOOR, where P_rep_hat = the probability that an independent re-sitting on these very
                   pages reproduces each pooled cell (low rate, high rate: TAU_RATE; gap: TAU_GAP), computed from
                   JUDGE-ONLY measurements (r3): the A-vs-B disagreement and single-rater INCORRECT share of each band's
                   genuine items and the single raters' planted sensitivity (``adjudicated_noise``) — no specificity
                   input, so true extraction error on native pages cannot move it.                       miss -> NO READING
  else PASS (READING).
  PER ROW (report-only annotation, ``row_fitness``): a language row whose own planted sensitivity < SENS_FLOOR or rests on
                   < ROW_MIN_VERIFIABLE verifiable planted items prints "judge fitness not shown for this language".
  The native INCORRECT share is printed REPORT-ONLY (it mixes judge error with true extraction error on exact text).
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

SENS_FLOOR = 0.80
NATIVE_T_CEIL = 0.05
TAU_RATE = 0.05
TAU_GAP = 0.07
TAU_AB = 0.08
PLANTED_U_EXCESS_MAX = 0.10
#: the construct-critical corruption kind (OCR misreads are character / digit level): its own floor on its own n
DIGIT_FLOOR = 0.70
DIGIT_MIN_VERIFIABLE = 30
#: the per-row (per-language) fitness annotation's own minimum n
ROW_MIN_VERIFIABLE = 20
MIN_DOCS = 3
MIN_VERIFIABLE = 150
MAX_UNVERIFIABLE = 0.5
P_REP_FLOOR = 0.95
B = 2000

Page = tuple[str, int, int, int]


def _band_arrays(pages: Sequence[Page]) -> tuple[np.ndarray, np.ndarray, list[str], int]:
    sums: dict[str, float] = {}
    cnts: dict[str, int] = {}
    nver = 0
    for doc, inc, ver, _g in pages:
        if ver <= 0:
            continue
        nver += ver
        sums[doc] = sums.get(doc, 0.0) + inc / ver
        cnts[doc] = cnts.get(doc, 0) + 1
    docs = sorted(sums)
    return (
        np.array([sums[d] for d in docs], dtype=float),
        np.array([cnts[d] for d in docs], dtype=float),
        docs,
        nver,
    )


def rate(pages: Sequence[Page]) -> float:
    s, c, _d, _v = _band_arrays(pages)
    return float(s.sum() / c.sum()) if c.sum() else float("nan")


def unverifiable_share(pages: Sequence[Page]) -> float:
    graded = sum(p[3] for p in pages)
    return 1.0 - (sum(p[2] for p in pages) / graded) if graded else 1.0


def cells(low: Sequence[Page], high: Sequence[Page]) -> tuple[float, float, float]:
    lo, hi = rate(low), rate(high)
    return lo, hi, lo - hi


def table_row(low: Sequence[Page], high: Sequence[Page], rng: np.random.Generator) -> dict:
    """One descriptive row: rates, gap, document-cluster bootstrap 95 % intervals, n. No verdict word."""
    ls, lc, ld, lv = _band_arrays(low)
    hs, hc, hd, hv = _band_arrays(high)
    row: dict = {
        "pages_low": int(lc.sum()),
        "pages_high": int(hc.sum()),
        "docs_low": len(ld),
        "docs_high": len(hd),
        "verifiable_low": lv,
        "verifiable_high": hv,
        "unverifiable_share_low": round(unverifiable_share(low), 4),
        "unverifiable_share_high": round(unverifiable_share(high), 4),
    }
    if not len(ld) or not len(hd):
        row.update(rate_low=None, rate_high=None, gap=None, ci_low=None, ci_high=None, ci_gap=None)
        return row
    rl, rh = ls.sum() / lc.sum(), hs.sum() / hc.sum()
    li = rng.integers(0, len(ld), size=(B, len(ld)))
    hi = rng.integers(0, len(hd), size=(B, len(hd)))
    bl = ls[li].sum(1) / lc[li].sum(1)
    bh = hs[hi].sum(1) / hc[hi].sum(1)
    bg = bl - bh

    def ci(x: np.ndarray) -> list[float]:
        return [round(float(np.quantile(x, 0.025)), 4), round(float(np.quantile(x, 0.975)), 4)]

    ok_l, ok_h = (
        len(ld) >= MIN_DOCS,
        len(hd) >= MIN_DOCS,
    )  # a < 3-document band has no estimable cluster interval
    row.update(
        rate_low=round(float(rl), 4),
        rate_high=round(float(rh), 4),
        gap=round(float(rl - rh), 4),
        ci_low=ci(bl) if ok_l else None,
        ci_high=ci(bh) if ok_h else None,
        ci_gap=ci(bg) if ok_l and ok_h else None,
        interval_note=""
        if ok_l and ok_h
        else "interval not estimable: a band has fewer than 3 documents",
    )
    return row


def _phi2(z: float) -> float:
    """P(|N(0,1)| <= z)."""
    return math.erf(z / math.sqrt(2.0))


def _adj(q: float) -> float:
    """P(majority of three independent ratings says INCORRECT) when one rating does with probability q."""
    return q * q * (3.0 - 2.0 * q)


def adjudicated_noise(d: float, r: float, s1: float) -> float:
    """Per-item variance of the ADJUDICATED label under a re-sitting, from JUDGE-ONLY measurements (r3, Fable r2 MAJOR-2):
    d = the A-vs-B disagreement share on the band's genuine items, r = the single raters' mean INCORRECT share there,
    s1 = the single raters' sensitivity on the planted items (truth INCORRECT). A two-class decomposition — a share t of
    truly-incorrect items rated INCORRECT w.p. s1, the rest w.p. f — solves r = (1 - t) f + t s1 and
    d / 2 = (1 - t) f (1 - f) + t s1 (1 - s1) on a fixed grid of t (the most conservative of the near-best fits); the
    adjudicated variance is then (1 - t) Q(f) (1 - Q(f)) + t Q(s1) (1 - Q(s1)), Q = ``_adj``. No native share enters, so
    true extraction error on the text layer cannot move it. If no fit lands within 0.01 of d / 2, the single-rater bound
    d / 2 is used (conservative)."""
    best: list[tuple[float, float]] = []
    for i in range(1001):
        t = i / 1000.0
        if t >= 1.0:
            break
        f = (r - t * s1) / (1.0 - t)
        if not 0.0 <= f <= 1.0:
            continue
        err = abs((1.0 - t) * f * (1.0 - f) + t * s1 * (1.0 - s1) - d / 2.0)
        qf, qs = _adj(f), _adj(s1)
        best.append((err, (1.0 - t) * qf * (1.0 - qf) + t * qs * (1.0 - qs)))
    if not best:
        return d / 2.0
    emin = min(e for e, _v in best)
    if emin > 0.01:
        return d / 2.0
    return max(v for e, v in best if e <= emin + 0.002)


def _band_resit_var(pages: Sequence[Page], noise: float) -> float:
    """Variance of ONE sitting's band rate given the truth: each verifiable item's ADJUDICATED-label variance ``noise``
    (``adjudicated_noise``) plus the noise of WHICH items a re-sitting finds verifiable (finite-population term on the
    observed fraction)."""
    tot = 0.0
    n = 0
    for _doc, inc, ver, graded in pages:
        if ver <= 0:
            continue
        n += 1
        f = inc / ver
        v_sel = (1.0 - ver / graded) * f * (1.0 - f) if graded > 0 else 0.0
        tot += (noise + v_sel) / ver
    return tot / (n * n) if n else float("inf")


def p_rep_hat(low: Sequence[Page], high: Sequence[Page], v_low: float, v_high: float) -> float:
    """P(an independent re-sitting reproduces each pooled cell within tolerance), from the per-item adjudicated label noise
    of each band (``adjudicated_noise``). Closed form, deterministic; the three cells combined as a product (validated
    against the explicit re-sitting in p12). No specificity input: true extraction error on native pages cannot move it."""
    vl = _band_resit_var(low, v_low)
    vh = _band_resit_var(high, v_high)
    sl, sh, sg = math.sqrt(2 * vl), math.sqrt(2 * vh), math.sqrt(2 * (vl + vh))
    if not all(math.isfinite(x) for x in (sl, sh, sg)):
        return 0.0  # an empty band: nothing to reproduce

    def p(tau: float, sd: float) -> float:
        return 1.0 if sd == 0.0 else _phi2(tau / sd)  # zero label variance reproduces exactly

    return p(TAU_RATE, sl) * p(TAU_RATE, sh) * p(TAU_GAP, sg)


def single_incorrect_share(a: Sequence[int], b: Sequence[int]) -> float:
    """The two single raters' mean INCORRECT share of the items each graded verifiable."""
    out = []
    for x in (a, b):
        ver = [g for g in x if g != 2]
        out.append(sum(g == 1 for g in ver) / len(ver) if ver else 0.0)
    return sum(out) / 2.0


def ab_disagreement(a: Sequence[int], b: Sequence[int]) -> float:
    """Share of items BOTH raters graded verifiable (label != 2) whose INCORRECT indicator differs (0 = none graded)."""
    both = [(x, y) for x, y in zip(a, b, strict=True) if x != 2 and y != 2]
    return sum((x == 1) != (y == 1) for x, y in both) / len(both) if both else 0.0


def row_fitness(planted_incorrect: int, planted_verifiable: int) -> str:
    """The PER-ROW (per-language) judge-fitness annotation (r3, Fable r2 MAJOR-1) — not a verdict word on the gap: a row
    whose own planted sensitivity is below SENS_FLOOR, or rests on fewer than ROW_MIN_VERIFIABLE verifiable planted items,
    prints "judge fitness not shown for this language" beside its rates (R-130-10 untouched)."""
    if (
        planted_verifiable < ROW_MIN_VERIFIABLE
        or planted_incorrect / planted_verifiable < SENS_FLOOR
    ):
        return "judge fitness not shown for this language"
    return ""


def card_verdict(
    low: Sequence[Page],
    high: Sequence[Page],
    low_a: Sequence[Page],
    high_a: Sequence[Page],
    low_b: Sequence[Page],
    high_b: Sequence[Page],
    d_low: float,
    d_high: float,
    r_low: float,
    r_high: float,
    planted_single_sens: float,
    planted_incorrect: int,
    planted_verifiable: int,
    planted_n: int,
    digit_incorrect: int,
    digit_verifiable: int,
    native_incorrect: int,
    native_transcription: int,
    native_verifiable: int,
) -> tuple[str, str, dict]:
    """Return (verdict, first failing reason, measures incl. every failing reason). ``low``/``high`` = the ADJUDICATED
    pooled bands; ``*_a`` / ``*_b`` = the same pages scored on rater A's labels alone and on rater B's labels alone;
    ``d_low`` / ``d_high`` = the A-vs-B disagreement share of each band's genuine items (``ab_disagreement``),
    ``r_low`` / ``r_high`` = the single raters' mean INCORRECT share there, ``planted_single_sens`` = the single raters' mean
    INCORRECT share of their verifiable planted items."""
    sens = planted_incorrect / planted_verifiable if planted_verifiable else 0.0
    planted_u = 1.0 - planted_verifiable / planted_n if planted_n else 1.0
    genuine_u = unverifiable_share([*low, *high])
    nat_inc = native_incorrect / native_verifiable if native_verifiable else 1.0
    nat_t = native_transcription / native_verifiable if native_verifiable else 1.0
    ca, cb = cells(low_a, high_a), cells(low_b, high_b)
    ab = [abs(x - y) for x, y in zip(ca, cb, strict=True)]
    ab_max = max(ab) if all(math.isfinite(x) for x in ab) else float("inf")
    _s, _c, ld, lv = _band_arrays(low)
    _s, _c, hd, hv = _band_arrays(high)
    v_lo = adjudicated_noise(d_low, r_low, planted_single_sens)
    v_hi = adjudicated_noise(d_high, r_high, planted_single_sens)
    pr = p_rep_hat(low, high, v_lo, v_hi)
    dsens = digit_incorrect / digit_verifiable if digit_verifiable else 0.0
    m: dict = {
        "sens_hat": round(sens, 4),
        "digit_sens_hat": round(dsens, 4),
        "planted_u_excess": round(planted_u - genuine_u, 4),
        "native_incorrect_share_report_only": round(nat_inc, 4),
        "native_t_share": round(nat_t, 4),
        "ab_max_diff": round(ab_max, 4) if math.isfinite(ab_max) else None,
        "ab_disagreement": [round(d_low, 4), round(d_high, 4)],
        "adjudicated_noise": [round(v_lo, 5), round(v_hi, 5)],
        "p_rep_hat": round(pr, 4),
    }
    checks: list[tuple[bool, str, str]] = [
        (
            unverifiable_share(low) > MAX_UNVERIFIABLE
            or unverifiable_share(high) > MAX_UNVERIFIABLE,
            "NO READING",
            "more than half the claims unverifiable (legibility)",
        ),
        (sens < SENS_FLOOR, "FAIL", "judge unfit: planted sensitivity below floor"),
        (
            digit_verifiable >= DIGIT_MIN_VERIFIABLE and dsens < DIGIT_FLOOR,
            "FAIL",
            "judge unfit: misses one-digit corruptions",
        ),
        (
            planted_u - genuine_u > PLANTED_U_EXCESS_MAX,
            "FAIL",
            "judge unfit: dodges planted items as unverifiable",
        ),
        (nat_t > NATIVE_T_CEIL, "FAIL", "judge unfit: invents misreads on exact native text"),
        (ab_max > TAU_AB, "FAIL", "judge unfit: raters A and B disagree beyond tolerance"),
        (
            len(ld) < MIN_DOCS or len(hd) < MIN_DOCS or lv < MIN_VERIFIABLE or hv < MIN_VERIFIABLE,
            "NO READING",
            "sample too small",
        ),
        (
            digit_verifiable < DIGIT_MIN_VERIFIABLE,
            "NO READING",
            "too few verifiable one-digit corruptions",
        ),
        (pr < P_REP_FLOOR, "NO READING", "not repeatable: rater label noise too high for this n"),
    ]
    failing = [(v, why) for bad, v, why in checks if bad]
    m["failing"] = [why for _v, why in failing]
    if failing:
        return failing[0][0], failing[0][1], m
    return "PASS", "reading", m
