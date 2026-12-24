"""XPROMPT — THE VERDICT of S2 and S3 (TASKPLAN-XB2 r2 XB2-D; CARD-XPROMPT sections 1, 2, 6, 7; K-1, K-7, K-8).

The card's rules as code that READS the rules data (``xprompt.margins.load_rules``): every bar, factor, level, margin
input and ladder level is a value of the rules file; the PROSE that states a rule this module implements is pinned
verbatim in ``IMPLEMENTED_PROSE`` (a reworded rule refuses until the code follows; never a silent divergence), and a
value the card has not filed refuses naming its key. Nothing here reads a label of THIS round before the tag.

S2 (label-free). Per rule, leg and language (card section 2; ``kb_map`` for the window's flags):
  H1 (M7)   X's distinct unrecovered drops: rate U / (S + U) over ``rules.H1.rate_max`` OR (Leg R) U per complete
            document over ``per_document_max_leg_r`` (``combine`` "OR"); both legs; an absolute bar (no floor).
  H2 (M10)  per call group, languages pooled: exact P(Bin(e_X + e_T, q) >= e_X) <= ``level``,
            q = factor n_X / (factor n_X + n_T), T = T1 + T2 (Leg S: S-T); both legs.
  H3        M9's coverage BELOW T-bar by the margin. H3d is REPORT-ONLY (``rules.H3d.enabled`` false, D-1381): its
            figure and whether it would have fired are printed; it is in no verdict.
  H4 (M1)   Leg S, en and ru: LOWER(T) - UPPER(X) > margin (from legs-bounds.json); clear reads "not read at S2".
  G1        M8 located share by THE EXCHANGE KEY (``exchange``, xprompt.margins.exchange: every 3^D assignment of
            which run a document calls X) in en AND ru; the word per language by ``kgq.word_per_language`` with the
            window's kgq null p and KG-Q power at ``kgq.claimed_rung``: N6 (null fires / blind by size / silent and
            under-powered), HOLDS, BELOW, CEILING ("no headroom"), silent and powered (NO GAIN).
  G2        STRUCK as a rule (``rules.G2.enabled`` false, D-1381): M8 located per chunk is PRINTED for T1, T2 and X,
            never a word "holds"; the limit "the gain rule reads the citable share, never the volume" is restated.
  X1        G1's figure by the MIRRORED exchange test in zh or fa while G1 holds: MIXED; an X1 that fires is relayed
            as its cell's reading whatever the stage word (``rules.X1.relay``); silent reads "not read: power not
            shown".
  N10       X-only raises at or over the n10 bar: P(Bin(r_X + r_T, q) >= r_X) <= ``n10.level``, q = X runs over all
            runs (1/3); fewer are printed and restated.
  PRECEDENCE (K-1 as the card states it in ``s2_precedence``, pinned verbatim):
    1 NO READING: a run-level guard (N1, N2, N3, N4a, N5a, N8, N9);
    2 HARM: any sighted harm rule fired, even beside a blind one; MIXED when X1 fires, or a harm rule fires while
      G1 holds;
    3 NO GAIN: G1 sighted and not holding in en or ru, even beside a blind harm rule;
    4 NO READING: a WINDOWED, BLOCKING pair the window shows blind (N5b); N4b; N6 on a BLOCKING pair; N10; G1
      blind in en or ru;
    5 PROCEED.
  Of record a blind rule only blocks PROCEED; a pair that is not WINDOWED, and H4 (no window entry), are never
  counted blind: H4 clear is "not read at S2", never "no harm". The CARD's word beside the stage word comes from
  ``card_word`` (HARM, NO GAIN, MIXED = FAIL).

S3 (labels; after the tag only). M12's L3 (gain), L4 (lost-handle ceiling), L5 (name recall), L6 (zh / fa never
offset) on ``xprompt.m12 score``'s figures; Leg S's L1 / L2 on the labelled comparison (``--labels-s``, contract gap
G-3; built, unreachable before the tag). PASS = S2 PROCEED standing, M12's gain, no L1 / L2 harm in en and ru, no L6.

    PYTHONPATH=<lane>/src:<lane>/eval/tools python -m xprompt.verdict guards --runs D... [--replay F] --out G
    python -m xprompt.verdict s2 --measures M --measures-s MS --bounds B --margins MG --window W --guards G \\
        --rules RULES --out verdict.json [--detail D] [--not-a-reading]
    python -m xprompt.verdict s3 (the s2 inputs) --m12 m12.json [--labels-s L] --out verdict-s3.json

Inputs of record must be of record (``of_record`` true); ``--not-a-reading`` accepts the rest, makes ``--window``,
``--guards`` and ``--measures-s`` optional, stamps the output NOT A READING and prints the verdict word for the C3 /
C4 harness only. Output text-free, byte-deterministic. Exit codes: 0 a verdict written (any word), 2 refused.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Mapping, Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any

from xprompt import margins as MG

VERDICT_SCHEMA = "xp-verdict/1"
GUARDS_SCHEMA = "xp-s2-guards/1"
WINDOW_SCHEMA = "xp-window/1"

#: the prose of the rules data that states a rule THIS module implements, verbatim (path -> text)
IMPLEMENTED_PROSE: dict[tuple[str, ...], str] = {
    ("rules", "H1", "combine"): "OR",
    ("rules", "H2", "test"): (
        "P(Bin(e_X + e_T, q) >= e_X) <= level, q = factor * n_X / (factor * n_X + n_T)"
    ),
    ("rules", "H3", "fires"): "tt - x > margin",
    ("rules", "H3d", "fires"): "tt - x > margin, only with units_min",
    ("rules", "H3d", "standing"): (
        "REPORT-ONLY (controller D-1381): the figure and whether it would have fired are printed; it is in no "
        "verdict (membership is a word list, about 15 units a run at units_min, no window)"
    ),
    ("rules", "H1", "per_document_denominator"): (
        "the complete documents of the DOCUMENT language (legr_size's count), never bootstrap.cluster_membership"
    ),
    ("rules", "H2", "printed_when_clear"): (
        "beside every clear H2, per leg and group: the smallest e_X that would have fired at the observed e_T, n_T, "
        "n_X"
    ),
    ("window", "h2_arithmetic"): (
        "H2's window entry is ARITHMETIC in S2's own geometry (D-1381, review M1): per group, at S1's own e_T and "
        "n_T (T1 and T2 pooled) and n_X = n_T / 2, the smallest e_X that fires rules.H2.test, as a share of n_X, is "
        "the rule's resolution; the pair is SIGHTED when that smallest firing e_X is at or under ceil(claimed_by_group "
        "x n_X) calls (integer counts: a plant at the claimed level would fire); blind in either group is blind for "
        "the pair; nothing is planted and window.h3_roles does not apply to H2"
    ),
    ("kb_map", "arithmetic_exemption"): (
        "a pair whose window_form is arithmetic (H2 on Leg R) is EXEMPT from kb_map.plants_zero, "
        "kb_map.plants_zero_primary, kb_map.caught, window.K1_not_caught and no_reading.N5b: nothing is planted for "
        "it, and window.h2_arithmetic alone decides sighted or blind (blind is still step 4)"
    ),
    ("kb_map", "plants_zero_primary"): (
        "after the tag, a WINDOWED, BLOCKING pair whose PRIMARY plants 0 in S1's window is BLIND (step 4); NOT "
        "APPLICABLE is the word for the other known-bads only"
    ),
    ("n10", "q"): "X runs over all runs of a document: 1/3 (option_b: 1/2)",
    ("n10", "blocks"): "P(Bin(r_x + r_t, q) >= r_x) <= level",
    ("n10", "r_x"): (
        "main-block documents whose X run raised (under option_b: X1 or X2) while every T run of the document "
        "completed"
    ),
    ("n10", "r_t"): "main-block documents whose T1 or T2 raised while every X run completed",
    ("no_reading", "N10"): (
        "X-only raises at or over the n10 bar (not zero tolerance): fewer are printed with their exception class and "
        "restated in every relay"
    ),
    ("rules", "L4", "unread"): (
        "under entries_min generic entries in en or ru: L4 is not read and M12's gain reads NO READING (the gain is "
        "withheld; NEVER S3 FAIL: a measure that could not be read is never harm and never a no-gain); in zh or fa: "
        "printed 'not read'"
    ),
    ("m12", "no_reading_word"): (
        "a language over unresolved_max_share: en or ru -> the S3 stage is NO READING; zh or fa -> that language "
        "is printed 'not read', L6 is not evaluated there and the stage word is not moved"
    ),
    ("m12", "strict_map_print"): (
        "S3 prints L3 under the strict map and the share of X's named entries that are names only by the clause; a "
        "PASS whose L3 holds only under the clause says so in its relay"
    ),
    ("rules", "H4", "fires"): "LOWER(T) - UPPER(X) > margin",
    (
        "rules",
        "G1",
        "holds",
    ): "exchange.holds, in en AND in ru; the word per language by kgq.word_per_language",
    ("rules", "X1", "fires"): "exchange.below in zh or fa: MIXED when G1 holds",
    ("rules", "X1", "silent_word"): "not read: power not shown (never 'no loss')",
    ("rules", "X1", "relay"): (
        "an X1 that fires is relayed as its own cell's reading whatever the stage word (it is the follow-up trigger "
        "of R-146-19 / R-146-20), also beside an unreadable G1"
    ),
    ("kgq", "null", "fires"): "p <= level",
    ("kgq", "null", "reach"): (
        "RULE level (D-1374): G1 and X1 are UNREADABLE (N6, step 4); the stage is not voided"
    ),
    ("rules", "L1", "harm"): "X - T < -margin",
    ("rules", "L2", "harm"): "X - T > margin (U share)",
    ("rules", "L6", "mixed"): "L1, L2 harm or L5 harm in zh or fa, or L3's difference with hi < 0",
    ("window", "K1_not_caught"): (
        "a known-bad at smallest_claimed that does not fire its rule under S1's margins: that rule is NO READING in "
        "that language; the smallest level caught is printed as its resolution"
    ),
    ("window", "K1_known_good"): (
        "the window's known-good (T2 scored as if X) firing a harm rule that two runs can carry (H1 and H2 on real "
        "raw output): NO READING for the stage (N5a); its H3 line reads 'not read (two runs)', never clear and never "
        "fired; G1's and X1's known-good is the kgq null, whose reach is the RULE (D-1374)"
    ),
    ("window", "two_runs"): (
        "two runs cannot hold T1, T2 and an X: on two-run material (S0's pair; the window's own T1 and T2) H3 has no "
        "known-good reading; the pair's two coverages and its floor are printed; G1 and X1 read by the two-label "
        "exchange and the kgq null"
    ),
    ("rules", "L3", "interval_of"): "T_not_name - FH_X",
    ("rules", "L5", "interval_of"): (
        "NR_X - NR_T (X minus T): hi < 0 = the interval of NR_T - NR_X lies wholly above 0"
    ),
    ("rules", "L5", "nr_counts"): "the surfaces each arm LISTED (D#10.4), whatever their kind",
    ("window", "K1_stage"): (
        "a WINDOWED, BLOCKING pair blind: the stage cannot read PROCEED (step 4); a sighted HARM or a NO GAIN still "
        "ends the card"
    ),
    ("window", "fact_route"): (
        "H4 has no window entry: it can fire at S2; when clear the report says 'not read at S2', never 'no harm', "
        "and that never blocks PROCEED (S3's L1 is its reading)"
    ),
    ("kb_map", "caught"): (
        "the PRIMARY known-bad at its claimed level fires the rule both ways; the 'also' known-bads and every other "
        "ladder level print as the rule's resolution and decide nothing"
    ),
}
#: K-1's five steps as this module implements them; the rules data's ``s2_precedence`` must state exactly these
S2_PRECEDENCE: tuple[str, ...] = (
    "1 NO READING: a run-level guard (N1, N2, N3, N4a, N5a, N8, N9)",
    "2 HARM: any sighted harm rule fired (H1, H2, H3, H4), even beside a blind rule; MIXED when X1 fires, or a "
    "harm rule fires in one language while G1 holds",
    "3 NO GAIN: G1 sighted and not holding in en or in ru, even beside a blind harm rule",
    "4 NO READING: a WINDOWED, BLOCKING (rule, language) pair of kb_map that the window shows blind (N5b); and, added "
    "by the card: N4b, N6 on a BLOCKING pair, N10, or G1 blind in en or ru",
    "5 PROCEED",
)
#: G1's word per language, first line that applies (``kgq.word_per_language``, compared verbatim)
G1_WORDS: tuple[str, ...] = (
    "the null fires, or blind by size -> NO READING (N6)",
    "X HOLDS -> GAIN on the quote half",
    "X is BELOW (the mirrored test, here in en or ru) -> NO GAIN",
    "the ceiling -> NO GAIN, no headroom",
    "X silent, power at claimed_rung >= power_min -> NO GAIN (no gain of half or more of today's uncitable quotes)",
    "X silent, power at claimed_rung < power_min -> NO READING (N6); the resolution is printed and relayed",
)
STEP1_IDS = ("N1", "N2", "N3", "N4a", "N5a", "N8", "N9")
HARM_RULES = ("H1", "H2", "H3", "H4")
#: the three runs S2 reads; on fewer (a known-good of two runs, KG0-live) H3 is "not read (two runs)" (DESIGN-S6 4)
THREE_RUNS = frozenset({"T1", "T2", "X"})
TWO_RUNS_WHY = "two runs"
#: CN-12 (DESIGN-S6B B9 m7): a non-blocking H3 language whose claimed_by_language is null
NO_RUNG_WHY = "no rung certified"
#: the rules two-run material cannot read: the window's known-good never reaches them (DESIGN-S6 section 4)
TWO_RUN_UNREAD = ("H3",)
#: rules the r1 card holds REPORT-ONLY or struck (``enabled`` false); this code implements them only so
REPORT_ONLY_RULES = ("H3d", "G2")
#: the window words (TASKPLAN-XB2 3.4 WINDOW); "nothing to plant" is blind for a BLOCKING pair
W_CAUGHT, W_BLIND, W_NA, W_NOTHING = "caught", "blind", "not applicable", "nothing to plant"
WINDOW_WORDS = (W_CAUGHT, W_BLIND, W_NA, W_NOTHING)
#: reading states of one (rule, leg, language)
FIRED, CLEAR, BLIND, UNREADABLE, NOT_READ = "fired", "clear", "blind", "unreadable", "not read"


def check_prose(rules: Mapping[str, Any]) -> None:
    probs = MG.prose_problems(rules) + MG.prose_problems(rules, IMPLEMENTED_PROSE)
    if list(MG.get(rules, "s2_precedence")) != list(S2_PRECEDENCE):
        probs.append(
            "s2_precedence: the stated precedence differs from the K-1 this code implements"
        )
    if list(MG.get(rules, "kgq", "word_per_language")) != list(G1_WORDS):
        probs.append(
            "kgq/word_per_language: the stated words differ from the table this code implements"
        )
    for rid in REPORT_ONLY_RULES:
        if MG.get(rules, "rules", rid, "enabled") is not False:
            probs.append(
                f"rules/{rid}/enabled is not false: the precedence this code implements holds no {rid}"
            )
    if probs:
        raise MG.Refused("rules data: " + "; ".join(probs[:6]))


def rule_languages(rules: Mapping[str, Any], rid: str) -> list[str]:
    v = MG.get(rules, "rules", rid, "languages")
    if isinstance(v, list):
        return [str(x) for x in v]
    if v == "pooled":
        return ["pooled"]
    return MG.languages(rules, str(v))


# ------------------------------------------------------------------------------------------------- rule functions
#: up to this n the tail is summed in exact integers; above it in log space (review m3: no count overflows)
BINOM_EXACT_N = 1000


def binom_upper_tail(n: int, k: int, q: float | Fraction) -> float:
    """P(Bin(n, q) >= k). Exact rational arithmetic for n <= BINOM_EXACT_N (q a Fraction; a float q is read as the
    nearest fraction with a denominator up to 10^9, so 0.6 is 3/5), log space (lgamma, log-sum-exp) above; no count
    overflows or crashes S2."""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    qf = q if isinstance(q, Fraction) else Fraction(q).limit_denominator(10**9)
    if qf <= 0:
        return 0.0
    if qf >= 1:
        return 1.0
    if n <= BINOM_EXACT_N:
        a, b = qf.numerator, qf.denominator
        c = b - a
        comb, pa, pc, total = math.comb(n, k), a**k, c ** (n - k), 0
        for i in range(k, n + 1):
            total += comb * pa * pc
            if i < n:
                comb = comb * (n - i) // (i + 1)
                pa *= a
                pc //= c
        return min(1.0, total / b**n)
    lq, l1q = math.log(float(qf)), math.log1p(-float(qf))
    lg = math.lgamma(n + 1)
    terms = [
        lg - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * lq + (n - i) * l1q
        for i in range(k, n + 1)
    ]
    top = max(terms)
    return min(1.0, math.exp(top) * math.fsum(math.exp(t - top) for t in terms))


def h1_reading(
    rules: Mapping[str, Any], leg: str, u: float | None, s: float | None, per_doc: float | None
) -> dict[str, Any]:
    """H1 on one leg and language. ``u`` distinct unrecovered drops, ``s`` stored facts, ``per_doc`` U per complete
    document (Leg R; None on Leg S). Unreadable when the derive layer is absent (``u`` None)."""
    rate_max = MG.number(rules, "rules", "H1", "rate_max")
    out: dict[str, Any] = {"u": u, "s": s, "rate_max": rate_max}
    if u is None or s is None:
        return out | {"state": UNREADABLE, "why": "no derive layer (N4b)"}
    rate = (u / (s + u)) if (s + u) else 0.0
    fires_rate = rate > rate_max
    fires_doc = False
    if leg == "R":
        doc_max = MG.number(rules, "rules", "H1", "per_document_max_leg_r")
        out["per_document_max"] = doc_max
        out["per_document"] = MG.rnd(per_doc)
        if per_doc is None:
            return out | {
                "rate": MG.rnd(rate),
                "state": UNREADABLE,
                "why": "no per-document figure (N4b)",
            }
        fires_doc = per_doc > doc_max
    out["rate"] = MG.rnd(rate)
    out["fires_rate"], out["fires_per_document"] = fires_rate, fires_doc
    return out | {"state": FIRED if (fires_rate or fires_doc) else CLEAR}


def h2_reading(rules: Mapping[str, Any], e_x: int, n_x: int, e_t: int, n_t: int) -> dict[str, Any]:
    factor = MG.number(rules, "rules", "H2", "factor")
    level = MG.number(rules, "rules", "H2", "level")
    out: dict[str, Any] = {
        "e_x": e_x,
        "n_x": n_x,
        "e_t": e_t,
        "n_t": n_t,
        "factor": factor,
        "level": level,
    }
    if n_x <= 0 or n_t <= 0:
        return out | {"state": UNREADABLE, "why": "no calls in an arm"}
    q = h2_q(factor, n_x, n_t)
    p = binom_upper_tail(e_x + e_t, e_x, q)
    out |= {"q": MG.rnd(float(q)), "p": MG.rnd(p), "state": FIRED if p <= level else CLEAR}
    if out["state"] == CLEAR:
        out["smallest_e_x_that_would_fire"] = h2_smallest_firing(rules, e_t, n_t, n_x)
    return out


def h2_smallest_firing(rules: Mapping[str, Any], e_t: int, n_t: int, n_x: int) -> int | None:
    """The smallest e_X in 1..n_X that fires ``rules.H2.test`` at these e_T, n_T, n_X (None: none can). Printed
    beside every clear H2 (``rules.H2.printed_when_clear``); at n_X = n_T / 2 it is H2's arithmetic window entry
    (``window.h2_arithmetic``: sighted when it is at or under ceil(claimed_by_group x n_X); XB2-E's window applies
    it)."""
    factor = MG.number(rules, "rules", "H2", "factor")
    level = MG.number(rules, "rules", "H2", "level")
    if n_x <= 0 or n_t <= 0:
        return None
    q = h2_q(factor, n_x, n_t)
    # P(Bin(e + e_T, q) >= e) falls as e grows (at most e_T misses in more trials): bisect, O(log n_X) tails
    if binom_upper_tail(n_x + e_t, n_x, q) > level:
        return None
    lo, hi = 1, n_x
    while lo < hi:
        mid = (lo + hi) // 2
        if binom_upper_tail(mid + e_t, mid, q) <= level:
            hi = mid
        else:
            lo = mid + 1
    return lo


def h2_q(factor: float, n_x: int, n_t: int) -> Fraction:
    """rules.H2.test's q = factor n_X / (factor n_X + n_T), exact (factor read from the rules)."""
    f = Fraction(str(factor))
    return f * n_x / (f * n_x + n_t)


def floor_rule_state(word: str, fires_on: str) -> str:
    """A floor-relative HARM rule's state from its side word (``margins.side_reading``)."""
    if word in ("BLIND", "CEILING"):
        return BLIND
    if word == "UNREADABLE":
        return UNREADABLE
    return FIRED if word == fires_on else CLEAR


# ------------------------------------------------------------------------------------------------- input adapters
def figure_x(detail: Mapping[str, Any], lang: str, figure: str) -> float | None:
    """f(X) over the clusters that hold all three runs' rows (``margins.detail_rows``; the floor reads T1 / T2)."""
    try:
        rows = MG.detail_rows(detail, lang, figure)
    except MG.Refused:
        return None
    clusters = sorted(set(rows["T1"]) & set(rows["T2"]) & set(rows["X"]))
    return MG.ratio(rows["X"], clusters) if clusters else None


def legr_readings(
    rules: Mapping[str, Any],
    measures: Mapping[str, Any],
    detail: Mapping[str, Any],
    margins: Mapping[str, Any],
    kgq: Mapping[str, Any] | None = None,
    gain_records: dict[str, dict[str, Any]] | None = None,
    report_only: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, str]], list[str]]:
    """(harm readings keyed "rule|leg|lang[|group]", gain words {rule: {lang: word}}, notes) of Leg R; the G1 / X1
    exchange records go into ``gain_records`` when given."""
    if gain_records is None:
        gain_records = {}
    if report_only is None:
        report_only = {}
    out: dict[str, dict[str, Any]] = {}
    notes: list[str] = []
    bl = measures.get("by_language") or {}
    mbl = margins.get("by_language") or {}
    # H1, Leg R: rate by chunk language, U per complete document by document language (XB2-C's two bases)
    x_derived = bool(((measures.get("runs") or {}).get("X") or {}).get("derived"))
    # rules.H1.per_document_denominator: legr_size's count of complete documents of the DOCUMENT language
    by_doc_lang = (measures.get("documents") or {}).get("by_document_language") or {}
    for lang in rule_languages(rules, "H1"):
        m7 = (bl.get(lang) or {}).get("M7") or {}
        ur = (m7.get("unrecovered_rate") or {}).get("X") or {}
        pd = (m7.get("unrecovered_per_document") or {}).get("X") or {}
        u = ur.get("k") if x_derived else None
        n = ur.get("n")
        s = None if u is None or n is None else float(n) - float(u)
        n_docs = int(by_doc_lang.get(lang, 0))
        if n_docs == 0:
            # no complete document of this DOCUMENT language: the per-document route has nothing to read
            rec = h1_reading(rules, "S", u, s, None)
            out[f"H1|R|{lang}"] = rec | {
                "per_document": "not applicable (no complete document of this language)"
            }
            continue
        per_doc: float | None = None
        if pd and not pd.get("missing") and pd.get("total") is not None:
            if int(pd.get("documents") or 0) != n_docs:
                raise MG.Refused(
                    f"measures: H1's per-document rows of {lang} cover {pd.get('documents')} documents, "
                    f"legr_size's count is {n_docs} (rules.H1.per_document_denominator)"
                )
            per_doc = float(pd["total"]) / n_docs
        rec = h1_reading(rules, "R", u, s, per_doc)
        out[f"H1|R|{lang}"] = rec | {"per_document_denominator": n_docs}
    # H2, Leg R: per call group, languages pooled
    out.update(h2_from_m10(rules, "R", measures.get("M10") or {}))
    # floor-relative rules
    gain: dict[str, dict[str, str]] = {"G1": {}, "X1": {}}
    two_runs = not THREE_RUNS <= set(measures.get("roles") or [])
    for rid, side, fires_on in (("H3", "below", "BELOW"), ("H3d", "below", "BELOW")):
        fig = str(MG.get(rules, "rules", rid, "figure"))
        for lang in rule_languages(rules, rid):
            blk = (mbl.get(lang) or {}).get(fig) or {"unreadable": True}
            f_x = figure_x(detail, lang, fig)
            word = MG.side_reading(blk, f_x, side)
            rec: dict[str, Any] = {
                "figure": fig,
                "word": word,
                "f_x": MG.rnd(f_x),
                "f_tbar": blk.get("f_tbar"),
            }
            rec |= {"margin": blk.get("margin"), "floor": blk.get("floor")}
            state = floor_rule_state(word, fires_on)
            if rid == "H3d":
                units_min = MG.number(rules, "figures", fig, "units_min")
                units = blk.get("den_tbar")
                rec["units_tbar"], rec["units_min"] = units, units_min
                if units is None or float(units) < units_min:
                    state = NOT_READ
                    rec["why"] = "under units_min"
            if two_runs and rid == "H3":
                # DESIGN-S6 section 4 (R-146-37): two runs cannot carry H3 (tt a self-coverage, or d = 0 by
                # identity; REVIEW-S6 m4: a one-sided coverage of one run against a pooled T-bar of another pair):
                # never clear, never fired; the coverage, T-bar and floor are printed
                out[f"{rid}|R|{lang}"] = rec | {"state": NOT_READ, "why": TWO_RUNS_WHY}
                continue
            if rid in REPORT_ONLY_RULES:
                rec["would_have_fired"] = state == FIRED
                rec["why"] = rec.get("why") or "report-only (rules.H3d.standing)"
                report_only[f"{rid}|R|{lang}"] = rec | {"state": NOT_READ}
            else:
                out[f"{rid}|R|{lang}"] = rec | {"state": state}
    # G2 is STRUCK (rules.G2.enabled false, checked in check_prose): its figure is printed for T1, T2, X, no act
    fig = str(MG.get(rules, "rules", "G2", "figure"))
    for lang in rule_languages(rules, "G2"):
        g2rec: dict[str, Any] = {
            "figure": fig,
            "state": NOT_READ,
            "why": "struck as a rule (rules.G2.status): printed, no act",
        }
        try:
            rows = MG.detail_rows(detail, lang, fig)
            docs = sorted(set(rows["T1"]) & set(rows["T2"]) & set(rows["X"]))
            for r in ("T1", "T2", "X"):
                g2rec[f"f_{r.lower()}"] = MG.rnd(MG.ratio(rows[r], docs)) if docs else None
        except MG.Refused:
            g2rec["why"] = "struck as a rule: no rows to print"
        report_only[f"G2|R|{lang}"] = g2rec
    g, recs, g_notes = exchange_words(rules, detail, kgq)
    gain["G1"], gain["X1"] = g["G1"], g["X1"]
    gain_records.update(recs)
    notes += g_notes
    return out, gain, notes


def _power_at(kgq: Mapping[str, Any], lang: str, rung: float) -> float | None:
    per = (kgq.get("power") or {}).get(lang) or {}
    for k, v in per.items():
        try:
            if abs(float(k) - rung) < 1e-9:
                return None if v is None else float(v)
        except ValueError:
            continue
    return None


def exchange_tests(ex: Mapping[str, Any], alpha: float, abs_min: float) -> dict[str, bool]:
    """The exchange key's tests on EXACT counts (``ex["exact"]`` from xprompt.margins.exchange), never on the 6-dp
    rounded figures it prints (review m7): holds, below, blind by size (each side), ceiling."""
    xe = ex["exact"]
    a, m = Fraction(str(alpha)), Fraction(str(abs_min))
    d, valid = Fraction(*xe["d"]), int(xe["valid"])
    return {
        "holds": d > m and Fraction(int(xe["ge"]), valid) <= a,
        "below": d < -m and Fraction(int(xe["le"]), valid) <= a,
        "blind_above": Fraction(int(xe["n_hi"]), valid) > a,
        "blind_below": Fraction(int(xe["n_lo"]), valid) > a,
        "ceiling": 1 - Fraction(*xe["f_t"]) <= m,
    }


def exchange_words(
    rules: Mapping[str, Any], detail: Mapping[str, Any], kgq: Mapping[str, Any] | None
) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, Any]], list[str]]:
    """G1 (en, ru) and X1 (zh, fa) by THE EXCHANGE KEY (DESIGN-G1, D-1374) on the T1 / T2 / X rows of their figure,
    and G1's word per language by ``kgq.word_per_language`` (first line that applies) with the window's kgq null
    and ladder power. Words: ABOVE (holds), BELOW, CEILING, WITHIN (silent: NO GAIN when powered), BLIND (N6: the
    null fires, blind by size, or silent and under-powered), UNREADABLE (N6)."""
    alpha = MG.number(rules, "exchange", "alpha_one_sided")
    level = MG.number(rules, "kgq", "null", "level")
    power_min = MG.number(rules, "kgq", "ladder", "power_min")
    rung = MG.number(rules, "kgq", "claimed_rung")
    notes: list[str] = []
    null_fires: bool | None = None
    if kgq is None:
        notes.append(
            "NOT A READING: no kgq (window) given: the null and the ladder power are not read"
        )
    else:
        p_null = (kgq.get("null") or {}).get("p")
        null_fires = None if p_null is None else float(p_null) <= level
    words: dict[str, dict[str, str]] = {"G1": {}, "X1": {}}
    recs: dict[str, dict[str, Any]] = {}
    for rid in ("G1", "X1"):
        fig = str(MG.get(rules, "rules", rid, "figure"))
        abs_min = MG.number(rules, "figures", fig, "abs_min")
        for lang in rule_languages(rules, rid):
            try:
                rows = MG.detail_rows(detail, lang, fig)
                docs = sorted(set(rows["T1"]) & set(rows["T2"]) & set(rows["X"]))
                three = {d: {k: rows[k][d] for k in ("T1", "T2", "X")} for d in docs}
                ex = MG.exchange(*MG.exchange_three(three))
            except MG.Refused as e:
                ex = {"readable": False, "why": str(e)}
            rec: dict[str, Any] = {
                "figure": fig,
                "exchange": ex,
                "abs_min": abs_min,
                "null_fires": null_fires,
            }
            t = exchange_tests(ex, alpha, abs_min) if ex.get("readable") else {}
            if not ex.get("readable"):
                w, why = "UNREADABLE", ex.get("why")
            elif kgq is not None and null_fires is None:
                w, why = "BLIND", "the window holds no kgq null p"
            elif null_fires:
                w, why = "BLIND", "the kgq null fires"
            elif rid == "G1" and t["blind_above"]:
                w, why = "BLIND", "blind by size"
            elif rid == "X1" and t["blind_below"]:
                w, why = "BLIND", "blind by size"
            elif rid == "G1" and t["holds"]:
                w, why = "ABOVE", "holds"
            elif t["below"]:
                w, why = "BELOW", "the mirrored test"
            elif rid == "X1":
                w, why = "WITHIN", "silent"
            elif t["ceiling"]:
                w, why = "CEILING", "no headroom"
            elif kgq is None:
                w, why = "WITHIN", "silent; power not read (no window: NOT A READING)"
            else:
                pw = _power_at(kgq, lang, rung)
                rec["power_at_claimed_rung"] = pw
                if pw is not None and pw >= power_min:
                    w, why = (
                        "WITHIN",
                        "silent, powered: no gain of half or more of today's uncitable quotes",
                    )
                else:
                    w, why = "BLIND", "silent and under-powered at the claimed rung (N6)"
            words[rid][lang] = w
            recs[f"{rid}|R|{lang}"] = rec | {"word": w, "why": why}
    return words, recs, notes


def h2_from_m10(
    rules: Mapping[str, Any], leg: str, m10: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    """H2 per call group from an M10 block (XB2-C: ``per_run.<role>.<group>.calls / window_ended``, ``readable``).
    X is the role "X"; T is every other role (Leg R: T1 + T2; Leg S: the S-T run)."""
    out: dict[str, dict[str, Any]] = {}
    per = m10.get("per_run") or {}
    for g in MG.get(rules, "rules", "H2", "groups"):
        key = f"H2|{leg}|pooled|{g}"
        if not m10 or not m10.get("readable", False) or "X" not in per:
            out[key] = {"state": UNREADABLE, "why": "M10 unreadable", "group": g}
            continue
        e_x = int(per["X"][g]["window_ended"])
        n_x = int(per["X"][g]["calls"])
        e_t = sum(int(v[g]["window_ended"]) for r, v in per.items() if r != "X")
        n_t = sum(int(v[g]["calls"]) for r, v in per.items() if r != "X")
        out[key] = h2_reading(rules, e_x, n_x, e_t, n_t) | {"group": g}
    return out


def legs_readings(
    rules: Mapping[str, Any], measures_s: Mapping[str, Any] | None
) -> dict[str, dict[str, Any]]:
    """H1 and H2 of Leg S (contract gap G-2: the same keys as Leg R's measures; no per-document bar on Leg S)."""
    out: dict[str, dict[str, Any]] = {}
    if measures_s is None:
        for lang in rule_languages(rules, "H1"):
            out[f"H1|S|{lang}"] = {
                "state": NOT_READ,
                "why": "no Leg S measures given (NOT A READING only)",
            }
        for g in MG.get(rules, "rules", "H2", "groups"):
            out[f"H2|S|pooled|{g}"] = {
                "state": NOT_READ,
                "why": "no Leg S measures given",
                "group": g,
            }
        return out
    bl = measures_s.get("by_language") or {}
    x_derived = bool(((measures_s.get("runs") or {}).get("X") or {}).get("derived"))
    for lang in rule_languages(rules, "H1"):
        ur = (((bl.get(lang) or {}).get("M7") or {}).get("unrecovered_rate") or {}).get("X") or {}
        u = ur.get("k") if x_derived else None
        n = ur.get("n")
        s = None if u is None or n is None else float(n) - float(u)
        out[f"H1|S|{lang}"] = h1_reading(rules, "S", u, s, None)
    out.update(h2_from_m10(rules, "S", measures_s.get("M10") or {}))
    return out


def h4_readings(rules: Mapping[str, Any], bounds: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    h4 = bounds.get("m1_h4") or {}
    for lang in rule_languages(rules, "H4"):
        blk = h4.get(lang) or {}
        rec = {k: blk.get(k) for k in ("lower_t", "upper_x", "margin", "floor", "room_below")}
        rec["resolution_smallest_uniform_loss"] = blk.get("resolution_smallest_uniform_loss")
        if blk.get("margin") is None or blk.get("lower_t") is None or blk.get("upper_x") is None:
            out[f"H4|S|{lang}"] = rec | {"state": UNREADABLE}
        elif blk.get("blind_below"):
            out[f"H4|S|{lang}"] = rec | {"state": BLIND}
        else:
            d = float(blk["lower_t"]) - float(blk["upper_x"])
            rec["lower_t_minus_upper_x"] = MG.rnd(d)
            out[f"H4|S|{lang}"] = rec | {"state": FIRED if d > float(blk["margin"]) else CLEAR}
    return out


# ------------------------------------------------------------------------------------------------- kb_map, window
def kb_pairs(rules: Mapping[str, Any]) -> dict[tuple[str, str, str], Mapping[str, Any]]:
    """(rule, leg, language) -> its kb_map pair (a pair with no leg takes its rule's only leg)."""
    out: dict[tuple[str, str, str], Mapping[str, Any]] = {}
    for p in MG.get(rules, "kb_map", "pairs"):
        rid = str(p["rule"])
        legs = list(MG.get(rules, "rules", rid, "legs"))
        leg = str(p.get("leg") or (legs[0] if len(legs) == 1 else ""))
        if not leg:
            raise MG.Refused(f"rules data: kb_map pair of {rid} names no leg and the rule has two")
        if rid == "H3":
            h3_claim_shape(p)
        for lang in p["languages"]:
            if (rid, leg, str(lang)) in out:
                raise MG.Refused(f"rules data: kb_map holds two pairs for {rid} {leg} {lang}")
            out[(rid, leg, str(lang))] = p
    return out


def h3_claim_shape(pair: Mapping[str, Any]) -> None:
    """CN-8 (TASKPLAN-XB2 3.8; R-146-37): an H3 pair holds ONE of "claimed_by_language" (a rung per language over
    EXACTLY the pair's languages) and "claimed"; both or neither refuses."""
    has_by, has_one = "claimed_by_language" in pair, "claimed" in pair
    langs = sorted(str(x) for x in pair.get("languages") or [])
    if has_by == has_one:
        raise MG.Refused(
            f"rules data: the kb_map H3 pair {langs} holds {'both' if has_by else 'neither'} of claimed and "
            "claimed_by_language (CN-8: exactly one)"
        )
    if has_by:
        by = pair["claimed_by_language"]
        if not isinstance(by, Mapping) or sorted(str(k) for k in by) != langs:
            raise MG.Refused(
                f"rules data: the kb_map H3 pair {langs}: claimed_by_language is not over exactly its languages"
            )
        # CN-12 (DESIGN-S6B B9 m7): null = no rung certified, allowed in a NON-blocking pair only
        nulls = sorted(str(k) for k, v in by.items() if v is None)
        if nulls and pair.get("blocking") is True:
            raise MG.Refused(
                f"rules data: the BLOCKING kb_map H3 pair {langs} holds no certified rung for {nulls} (CN-12: a null "
                "is allowed in a non-blocking pair only)"
            )
        bad = sorted(
            str(k)
            for k, v in by.items()
            if v is not None and (isinstance(v, bool) or not isinstance(v, int | float))
        )
        if bad:
            raise MG.Refused(
                f"rules data: the kb_map H3 pair {langs}: claimed_by_language {bad} is not a rung"
            )


def h3_claim(pair: Mapping[str, Any], lang: str) -> float | None:
    """The claimed rung of an H3 pair in one language (CN-8): claimed_by_language[lang], or the one claimed; None
    when no rung is certified there (CN-12: a non-blocking pair only)."""
    h3_claim_shape(pair)
    if "claimed_by_language" in pair:
        v = pair["claimed_by_language"][lang]
        return None if v is None else float(v)
    return float(pair["claimed"])


def no_rung_certified(
    pairs: Mapping[tuple[str, str, str], Mapping[str, Any]], key: tuple[str, str, str]
) -> bool:
    """CN-12: an H3 (rule, leg, language) whose non-blocking pair certifies no rung there."""
    p = pairs.get(key)
    return key[0] == "H3" and p is not None and h3_claim(p, key[2]) is None


def is_arithmetic(pair: Mapping[str, Any]) -> bool:
    """A kb_map pair whose window entry is arithmetic (``window_form``; H2 on Leg R): kb_map.arithmetic_exemption."""
    return str(pair.get("window_form") or "").startswith("arithmetic")


def key_parts(key: str) -> tuple[str, str, str]:
    rid, leg, lang = key.split("|")[:3]
    return rid, leg, lang


def window_words(
    rules: Mapping[str, Any],
    window: Mapping[str, Any] | None,
    margins_sha: str,
    t_run_ids: Mapping[str, Any],
    not_a_reading: bool,
) -> tuple[dict[tuple[str, str, str], str], list[str], list[str]]:
    """({(rule, leg, lang): word}, N5a reasons, notes) from window.json (XB2-E; adapter keys: ``schema``,
    ``margins_sha256``, ``runs`` {T1, T2: run id}, ``pairs`` [{rule, leg, language, word}], ``known_good``
    {``fired``: [ids]}; a whole-window ``word`` "NO READING" with its ``reason``, D-1385). A WINDOWED pair the window
    does not cover is N5a (the window is incomplete)."""
    pairs = kb_pairs(rules)
    windowed = sorted(
        k for k, p in pairs.items() if p.get("windowed") is True and k[0] not in MG.EXCHANGE_RULES
    )
    gain_windowed = any(
        p.get("windowed") is True and k[0] in MG.EXCHANGE_RULES for k, p in pairs.items()
    )
    notes: list[str] = []
    if window is None:
        if not not_a_reading:
            raise MG.Refused(
                "verdict s2 needs window.json of record (N5a: the window check of S2 step 5)"
            )
        notes.append("NOT A READING: no window given; no pair is read blind by the window")
        return {}, [], notes
    if window.get("schema") != WINDOW_SCHEMA:
        raise MG.Refused(f"window.json: schema is not {WINDOW_SCHEMA!r}")
    if window.get("margins_sha256") != margins_sha:
        raise MG.Refused(
            "window.json was built from other margins (N5a: the window must use S1's margins.json)"
        )
    wr = window.get("runs") or {}
    for role in ("T1", "T2"):
        if t_run_ids.get(role) is not None and wr.get(role) != t_run_ids.get(role):
            raise MG.Refused(f"window.json's {role} is another run than the measures' (N5a)")
    words: dict[tuple[str, str, str], str] = {}
    for e in window.get("pairs") or []:
        rid = str(e["rule"])
        legs = list(MG.get(rules, "rules", rid, "legs"))
        k = (rid, str(e.get("leg") or (legs[0] if len(legs) == 1 else "")), str(e["language"]))
        w = str(e["word"])
        if w not in WINDOW_WORDS:
            raise MG.Refused(f"window.json: word {w!r} for {k} is not one of {WINDOW_WORDS}")
        if k in pairs and is_arithmetic(pairs[k]) and w not in (W_CAUGHT, W_BLIND):
            raise MG.Refused(
                f"window.json: word {w!r} for the arithmetic pair {k}: window.h2_arithmetic decides only sighted "
                "(caught) or blind (kb_map.arithmetic_exemption)"
            )
        if k in words and words[k] != w:
            # a pair read per group (H2): blind in any group is blind for the pair
            w = (
                W_BLIND
                if W_BLIND in (w, words[k])
                else (W_NOTHING if W_NOTHING in (w, words[k]) else words[k])
            )
        words[k] = w
    n5a = []
    top = window.get("word")
    if top is not None:
        # XB2-E's whole-window word (controller D-1385: identical T1 / T2, window.identical_runs): no pair rows, so
        # every WINDOWED pair is uncovered (N5a); the cause is printed first so the relay never shows it unexplained
        if top != "NO READING":
            raise MG.Refused(f"window.json: top-level word {top!r} is not 'NO READING'")
        n5a.append(f"window NO READING: {window.get('reason') or 'no reason given'}")
    for k in windowed:
        if k not in words and not no_rung_certified(pairs, k):
            n5a.append(f"window: no entry for the WINDOWED pair {k[0]} {k[1]} {k[2]}")
    for k in words:
        if k[0] in MG.EXCHANGE_RULES:
            notes.append(
                f"window: a pairs entry for {k} is printed, never used (G1 / X1 read the kgq entry)"
            )
        elif k in pairs and pairs[k].get("windowed") is not True:
            notes.append(f"window: an entry for the not-windowed pair {k} is printed, never used")
    if gain_windowed and not isinstance(window.get("kgq"), Mapping):
        n5a.append("window: no kgq entry (G1's window entry: the null and the KG-Q ladder)")
    fired = sorted(str(f) for f in (window.get("known_good") or {}).get("fired") or [])
    two_run = [f for f in fired if f.split("|")[0] in TWO_RUN_UNREAD]
    if two_run:
        notes.append(
            f"window: the known-good's {two_run}: not read ({TWO_RUNS_WHY}): T2 as X against T1 alone cannot carry "
            "H3 (DESIGN-S6 section 4); never N5a, never clear"
        )
    harm_fired = [f for f in fired if f.split("|")[0] in HARM_RULES and f not in two_run]
    if harm_fired:
        n5a.append(f"window: the known-good (T2 read as if X) fired {harm_fired}")
    if len(harm_fired) + len(two_run) < len(fired):
        notes.append(
            f"window: the known-good also fired {[f for f in fired if f not in harm_fired + two_run]}: printed, not N5a "
            "(window.K1_known_good reaches harm rules; G1's known-good is the kgq null, reach the rule)"
        )
    return words, n5a, notes


# ------------------------------------------------------------------------------------------------- the S2 decision
def gain_holds(rules: Mapping[str, Any], gain: Mapping[str, Mapping[str, str]]) -> bool:
    """G1 holds (ABOVE by the exchange key) in every cell (en AND ru): the "while G1 holds" of step 2."""
    return all(gain.get("G1", {}).get(lang) == "ABOVE" for lang in rule_languages(rules, "G1"))


def n10_reading(
    rules: Mapping[str, Any], r_x: int, r_t: int, *, four_runs: bool = False
) -> dict[str, Any]:
    """N10 (``n10``): blocks when P(Bin(r_x + r_t, q) >= r_x) <= level, q = X runs over all runs of a document:
    1/3 (option_b's four runs T1, X1, T2, X2: 1/2; ``n10.q`` pinned verbatim). Door: with r_t = 0 the smallest
    blocking r_x must equal ``n10.with_none_in_t`` (three_runs / four_runs)."""
    level = MG.number(rules, "n10", "level")
    q = Fraction(1, 2) if four_runs else Fraction(1, 3)
    key = "four_runs" if four_runs else "three_runs"
    want = int(MG.number(rules, "n10", "with_none_in_t", key))
    first = next(k for k in range(1, 100) if binom_upper_tail(k, k, q) <= level)
    if first != want:
        raise MG.Refused(f"rules data: n10.with_none_in_t.{key} {want} is not the bar's {first}")
    p = binom_upper_tail(r_x + r_t, r_x, q) if r_x > 0 else 1.0
    blocks = r_x > 0 and p <= level
    return {
        "r_x": r_x,
        "r_t": r_t,
        "q": MG.rnd(float(q)),
        "p": MG.rnd(p),
        "level": level,
        "blocks": blocks,
    }


def decide_s2(
    rules: Mapping[str, Any],
    harm: Mapping[str, Mapping[str, Any]],
    gain: Mapping[str, Mapping[str, str]],
    run_level: Mapping[str, Sequence[str]],
    window: Mapping[tuple[str, str, str], str],
    n4b: Sequence[str],
    n10: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """K-1's five steps over the normalized readings. Returns the stage word, the step, the firing ids, the per-pair
    words and the card word."""
    pairs = kb_pairs(rules)
    cells = rule_languages(rules, "G1")
    printed = rule_languages(rules, "X1")
    per_pair: dict[str, str] = {}
    blind_nb: list[
        str
    ] = []  # every blind / unread NOT-blocking rule: relayed beside the stage word (D-1390)
    for key, rec in sorted(harm.items()):
        rid, leg, lang = key_parts(key)
        p = pairs.get((rid, leg, lang)) or {}
        state = rec["state"]
        wword = window.get((rid, leg, lang))
        if state == FIRED:
            per_pair[key] = "fired"
        elif rid == "H1" and leg in n4b:
            # REVIEW-XB2F M1 (b): a derive refusal in any run of the leg leaves H1 unread, never "clear"
            per_pair[key] = (
                "NO READING (N4b: a run of this leg has no derive row for every document)"
            )
            if p.get("blocking") is not True:
                blind_nb.append(f"{key} (N4b)")
        elif state == CLEAR and no_rung_certified(pairs, (rid, leg, lang)):
            # CN-12 / DESIGN-S6B B9 m7: a silent H3 where no rung is certified is not read; never blocks PROCEED
            per_pair[key] = f"not read ({NO_RUNG_WHY})"
            blind_nb.append(f"{key} ({NO_RUNG_WHY})")
        elif state == NOT_READ and rec.get("why") == TWO_RUNS_WHY:
            per_pair[key] = (
                f"not read ({TWO_RUNS_WHY})"  # never clear, never fired, never blind (DESIGN-S6 4)
            )
        elif state in (BLIND, UNREADABLE) and p.get("blocking") is True:
            per_pair[key] = "NO READING (N6)"
        elif state in (BLIND, UNREADABLE, NOT_READ):
            # review M5 / D-1390: never the clear word for a rule that did not read clear; not blocking, so the
            # stage word follows the blocking map, and the relay lists it
            why = rec.get("why") or "no data"
            per_pair[key] = f"NO READING ({state}: {why}; not blocking)"
            blind_nb.append(f"{key} ({state}: {why})")
        elif p.get("windowed") is True and wword is not None and is_arithmetic(p):
            # kb_map.arithmetic_exemption: window.h2_arithmetic alone decides; no known-bad, no N5b by name
            per_pair[key] = (
                "clear (window.h2_arithmetic: sighted at the claimed level)"
                if wword == W_CAUGHT
                else "NO READING (window.h2_arithmetic: blind at the claimed level; step 4)"
                if p.get("blocking") is True
                else str(p.get("clear_word") or "not read")
            )
            if wword != W_CAUGHT and p.get("blocking") is not True:
                blind_nb.append(f"{key} (window.h2_arithmetic: blind)")
        elif p.get("windowed") is True and wword is not None:
            if wword == W_CAUGHT:
                per_pair[key] = "clear (the window caught its known-bad at the claimed level)"
            elif wword in (W_BLIND, W_NOTHING):
                per_pair[key] = (
                    "NO READING (N5b: the window shows the rule blind at the card's level)"
                    if p.get("blocking") is True
                    else str(p.get("clear_word") or "not read")
                )
                if p.get("blocking") is not True:
                    blind_nb.append(f"{key} (the window: {wword})")
            else:
                per_pair[key] = "clear (the window's known-bad is not applicable here)"
        else:
            per_pair[key] = str(p.get("clear_word") or "clear")
    x1_words: dict[str, str] = {}
    for lang, w in sorted(gain.get("X1", {}).items()):
        if w == "BELOW":
            x1_words[lang] = "fired: relayed as its cell's reading (rules.X1.relay)"
        elif w == "WITHIN":
            x1_words[lang] = str(MG.get(rules, "rules", "X1", "silent_word"))
        else:
            x1_words[lang] = "not read (the null fires, blind by size, or unreadable)"
    out: dict[str, Any] = {
        "per_pair": per_pair,
        "gain": {k: dict(v) for k, v in gain.items()},
        "x1_relay": sorted(lang for lang in printed if gain.get("X1", {}).get(lang) == "BELOW"),
        "x1_words": x1_words,
        "blind_not_blocking": blind_nb,
    }
    # step 1
    step1 = {nid: list(run_level.get(nid) or []) for nid in STEP1_IDS if run_level.get(nid)}
    if step1:
        return out | {"word": "NO READING", "step": 1, "firing": sorted(step1), "why": step1}
    holds = gain_holds(rules, gain)
    out["gain_holds_en_ru"] = holds
    # step 2
    fired = sorted(k for k, r in harm.items() if r["state"] == FIRED)
    x1 = sorted(lang for lang in printed if gain.get("X1", {}).get(lang) == "BELOW")
    if fired or (x1 and holds):
        firing = fired + ([f"X1|R|{lang}" for lang in x1] if holds else [])
        return out | {"word": "MIXED" if holds else "HARM", "step": 2, "firing": firing}
    # step 3
    no_gain = [
        f"G1|R|{lang}"
        for lang in cells
        if gain.get("G1", {}).get(lang) in ("WITHIN", "CEILING", "BELOW")
    ]
    if no_gain:
        return out | {"word": "NO GAIN", "step": 3, "firing": sorted(no_gain)}
    # step 4
    blocks: list[str] = []
    for (rid, leg, lang), p in sorted(pairs.items()):
        if rid in MG.EXCHANGE_RULES:
            continue  # G1 / X1: their window entry acts through their word (N6 below), never as N5b
        if p.get("windowed") is not True or p.get("blocking") is not True:
            continue
        if is_arithmetic(p):
            # kb_map.arithmetic_exemption: not N5b; blind by window.h2_arithmetic is still step 4
            if window.get((rid, leg, lang)) == W_BLIND:
                blocks.append(f"H2-arithmetic-blind:{rid}|{leg}|{lang}")
            continue
        if window.get((rid, leg, lang)) in (W_BLIND, W_NOTHING):
            blocks.append(f"N5b:{rid}|{leg}|{lang}")
    blocks += [f"N4b:{leg}" for leg in n4b]
    for key, rec in sorted(harm.items()):
        if (
            rec["state"] in (BLIND, UNREADABLE)
            and (pairs.get(key_parts(key)) or {}).get("blocking") is True
        ):
            blocks.append(f"N6:{key}")
    if n10 is not None and n10.get("blocks"):
        blocks.append(f"N10:{n10['r_x']}")
    blocks += [
        f"N6:G1|R|{lang}"
        for lang in cells
        if gain.get("G1", {}).get(lang) in ("BLIND", "UNREADABLE")
    ]
    if blocks:
        return out | {"word": "NO READING", "step": 4, "firing": blocks}
    return out | {"word": "PROCEED", "step": 5, "firing": []}


def card_word(rules: Mapping[str, Any], stage: str, word: str) -> str:
    cw = MG.get(rules, "card_word")
    key = f"S3 {word}" if stage == "S3" and word in ("PASS", "FAIL") else word
    if key not in cw:
        raise MG.Refused(f"rules data: card_word holds no entry for {key!r}")
    return str(cw[key])


# ------------------------------------------------------------------------------------------------- guards
def guards(run_dirs: Sequence[Path], replay: Path | None) -> dict[str, Any]:
    """The run-level guards of S2 step 1 from the five S1 runs and the arm-T replay: N1 a VOID run, N2 an engine
    identity moved or unread across the runs (xprompt.sidefile.identity_problems, production's compare), N8 the
    replay not EQUAL. N9 (a guard of the label kit) has no input at S2: empty. N1 also reads run.json ``incomplete``
    (a run the runtime call ceiling cut, D-1393) with its cause, whatever the run's other fields say."""
    from xprompt import sidefile as SF

    runs = [SF.load_run(d) for d in run_dirs]
    out: dict[str, Any] = {
        "schema": GUARDS_SCHEMA,
        "runs": {r.run_dir.name: r.run_json.get("run_id") for r in runs},
        "N1": [f"{r.run_dir.name}: VOID" for r in runs if r.run_json.get("void")]
        + [
            f"{r.run_dir.name}: {MG.incomplete_cause(r.run_json)} (incomplete: NO READING, D-1393)"
            for r in runs
            if MG.incomplete_cause(r.run_json)
        ],
        "N2": SF.identity_problems(runs),
        "N9": [],
        "incomplete": [
            f"{r.run_dir.name}: {MG.incomplete_cause(r.run_json)}"
            for r in runs
            if MG.incomplete_cause(r.run_json)
        ],
    }
    if replay is None:
        out["N8"] = ["no arm-T replay given"]
        out["replay"] = None
    else:
        rep = json.loads(replay.read_text(encoding="utf-8"))
        res = str(rep.get("result") or rep.get("verdict") or "")
        out["N8"] = [] if res == "EQUAL" else [f"the arm-T replay reads {res or 'nothing'!r}"]
        out["replay"] = {"sha256": MG.sha256_file(replay), "result": res}
    return out


# ------------------------------------------------------------------------------------------------- S2 assembly
def _of_record(
    obj: Mapping[str, Any] | None, name: str, not_a_reading: bool, notes: list[str]
) -> None:
    if obj is None:
        return
    if not obj.get("of_record", False):
        if not not_a_reading:
            raise MG.Refused(f"{name} is not of record: pass --not-a-reading (N4a)")
        notes.append(f"NOT A READING: {name} is not of record")


def derive_refusals(
    measures: Mapping[str, Any], measures_s: Mapping[str, Any] | None
) -> dict[str, list[str]]:
    """N4b (card 4.2 row 17: ANY derive refusal; REVIEW-XB2F M1 (b)): per leg, every run with no derive layer, and
    (Leg R) every run with a document that has no derive row (M7's per-document ``missing``), T runs as well as X."""
    out: dict[str, list[str]] = {}
    for leg, m in (("R", measures), ("S", measures_s)):
        if m is None:
            continue
        why: list[str] = []
        for role, blk in sorted((m.get("runs") or {}).items()):
            if not bool((blk or {}).get("derived")):
                why.append(f"run {role}: no derive layer")
        for lang, b in sorted((m.get("by_language") or {}).items()):
            pd = ((b or {}).get("M7") or {}).get("unrecovered_per_document") or {}
            for role, r in sorted(pd.items()):
                if isinstance(r, Mapping) and int(r.get("missing") or 0) > 0:
                    why.append(
                        f"run {role}: {r['missing']} {lang} document(s) without a derive row"
                    )
        if why:
            out[leg] = why
    return out


def size_min_by_language(rules: Mapping[str, Any]) -> dict[str, float]:
    """CN-10 (TASKPLAN-XB2 3.8; R-146-37): legr_size.complete_documents_min_per_language is an int (every language)
    or an object {language: int} over EXACTLY languages.all; a missing or extra language refuses."""
    langs = list(MG.languages(rules, "all"))
    v = MG.get(rules, "legr_size", "complete_documents_min_per_language")
    if isinstance(v, Mapping):
        if sorted(str(k) for k in v) != sorted(langs):
            raise MG.Refused(
                "rules data: legr_size.complete_documents_min_per_language is not over exactly languages.all "
                f"({sorted(v)} against {sorted(langs)})"
            )
        out = {lang: v[lang] for lang in langs}
    else:
        out = dict.fromkeys(langs, v)
    for lang, n in out.items():
        if isinstance(n, bool) or not isinstance(n, int | float):
            raise MG.Refused(
                f"rules data: legr_size.complete_documents_min_per_language {lang} is not a number"
            )
    return {lang: float(n) for lang, n in out.items()}


def incomplete_causes(
    measures: Mapping[str, Any] | None,
    measures_s: Mapping[str, Any] | None,
    bounds: Mapping[str, Any] | None,
    guards_rec: Mapping[str, Any] | None,
) -> list[str]:
    """D-1393: every run the runtime call ceiling cut, in any leg, with its cause: from guards.json (``verdict
    guards`` reads each run's run.json ``incomplete``), legs-bounds.json (Leg S's two runs) and any measures run
    block that carries the run.json fields."""
    out: list[str] = []
    if guards_rec is not None:
        if guards_rec.get("schema") != GUARDS_SCHEMA:
            raise MG.Refused(f"guards.json: schema is not {GUARDS_SCHEMA!r}")
        out += [f"run {c}" for c in guards_rec.get("incomplete") or []]
    out += [f"Leg S (legs-bounds) {c}" for c in (bounds or {}).get("incomplete") or []]
    for leg, m in (("R", measures), ("S", measures_s)):
        for role, blk in sorted(((m or {}).get("runs") or {}).items()):
            cause = MG.incomplete_cause(blk) if isinstance(blk, Mapping) else None
            if cause:
                out.append(f"Leg {leg} {role}: {cause}")
    return out


def incomplete_s2(
    rules: Mapping[str, Any], cut: Sequence[str], notes: list[str], not_a_reading: bool
) -> dict[str, Any]:
    """S2 when a run is incomplete (D-1393): NO READING at step 1 (N1) with every cause; nothing else is read, so
    no figure of a partial run reaches a word."""
    why = [f"{c} (incomplete: NO READING, D-1393)" for c in cut]
    return {
        "schema": VERDICT_SCHEMA,
        "stage": "S2",
        "word": "NO READING",
        "card_word": card_word(rules, "S2", "NO READING"),
        "step": 1,
        "firing": ["N1"],
        "why": {"N1": why},
        "per_pair": {},
        "gain": {},
        "readings": {},
        "run_level": {"N1": why},
        "incomplete": list(cut),
        "limits": [str(MG.get(rules, "rules", "G2", "limit"))],
        "notes": [*notes, "an incomplete run: no figure is read (never a reading on partial data)"],
        "of_record": not not_a_reading,
        "stamp": "NOT A READING" if not_a_reading else "of record",
    }


def build_s2(
    rules: Mapping[str, Any],
    *,
    measures: Mapping[str, Any],
    detail: Mapping[str, Any],
    margins: Mapping[str, Any],
    margins_sha: str,
    bounds: Mapping[str, Any],
    measures_s: Mapping[str, Any] | None = None,
    window: Mapping[str, Any] | None = None,
    guards_rec: Mapping[str, Any] | None = None,
    not_a_reading: bool = False,
    rules_sha: str | None = None,
) -> dict[str, Any]:
    check_prose(rules)
    MG.option_b_door(rules)
    notes = MG.door(rules, not_a_reading)
    cut = incomplete_causes(measures, measures_s, bounds, guards_rec)
    if cut:
        return incomplete_s2(rules, cut, notes, not_a_reading)
    for obj, name in (
        (measures, "measures.json"),
        (margins, "margins.json"),
        (bounds, "legs-bounds.json"),
    ):
        _of_record(obj, name, not_a_reading, notes)
    _of_record(measures_s, "the Leg S measures", not_a_reading, notes)
    if measures_s is None and not not_a_reading:
        raise MG.Refused(
            "verdict s2 needs the Leg S measures of record (--measures-s: H1 and H2 read both legs)"
        )
    if guards_rec is None and not not_a_reading:
        raise MG.Refused("verdict s2 needs guards.json of record (N1, N2, N8: `verdict guards`)")
    if rules_sha is not None and margins.get("rules_sha256") not in (None, rules_sha):
        raise MG.Refused("margins.json was made under another rules file")
    figs = MG.legr_figures(rules)
    if margins.get("tt_rows_sha256") != MG.tt_block_sha256(detail, figs):
        raise MG.Refused(
            "margins.json was not made from these T1 / T2 rows (other runs or another detail file)"
        )
    roles = set(measures.get("roles") or [])
    if roles != {"T1", "T2", "X"}:
        raise MG.Refused(f"measures.json holds roles {sorted(roles)}: S2 reads T1, T2 and X")
    run_ids = {r: (measures.get("runs") or {}).get(r, {}).get("run_id") for r in ("T1", "T2", "X")}
    s_ids = {r: ((measures_s or {}).get("runs") or {}).get(r, {}).get("run_id") for r in ("T", "X")}
    missing = [r for r, v in run_ids.items() if not v] + [
        f"S-{r}" for r, v in s_ids.items() if measures_s is not None and not v
    ]
    if missing and not not_a_reading:
        raise MG.Refused(
            f"measures: no run_id for {missing}: the window's and the guards' run checks need them"
        )
    wwords, n5a, w_notes = window_words(rules, window, margins_sha, run_ids, not_a_reading)
    notes += w_notes
    kgq = (window or {}).get("kgq") if isinstance((window or {}).get("kgq"), Mapping) else None
    gain_records: dict[str, dict[str, Any]] = {}
    report_only: dict[str, dict[str, Any]] = {}
    harm, gain, g_notes = legr_readings(
        rules, measures, detail, margins, kgq, gain_records, report_only
    )
    notes += g_notes
    harm.update(legs_readings(rules, measures_s))
    harm.update(h4_readings(rules, bounds))
    run_level: dict[str, list[str]] = {nid: [] for nid in STEP1_IDS}
    run_level["N5a"] = n5a
    # N3: Leg R under its size in any language
    size_min = size_min_by_language(rules)
    by_doc_lang = (measures.get("documents") or {}).get("by_document_language") or {}
    for lang in MG.languages(rules, "all"):
        if float(by_doc_lang.get(lang, 0)) < size_min[lang]:
            run_level["N3"].append(
                f"Leg R {lang}: {by_doc_lang.get(lang, 0)} complete documents < {size_min[lang]:g}"
            )
    if guards_rec is not None:
        if guards_rec.get("schema") != GUARDS_SCHEMA:
            raise MG.Refused(f"guards.json: schema is not {GUARDS_SCHEMA!r}")
        have = set((guards_rec.get("runs") or {}).values())
        want = {v for v in run_ids.values() if v} | {
            (measures_s or {}).get("runs", {}).get(r, {}).get("run_id")
            for r in ((measures_s or {}).get("runs") or {})
        }
        want.discard(None)
        if not want <= have:
            raise MG.Refused("guards.json was made from other runs than the measures'")
        for nid in ("N1", "N2", "N8", "N9"):
            run_level[nid] = run_level.get(nid, []) + list(guards_rec.get(nid) or [])
    else:
        notes.append("NOT A READING: no guards.json (N1, N2, N8 not read)")
    # N4b: a derive refusal in any run of a leg (card 4.2 row 17; REVIEW-XB2F M1 (b): T1 and T2 as well as X)
    n4b_why = derive_refusals(measures, measures_s)
    n4b = sorted(n4b_why)
    for leg, why in sorted(n4b_why.items()):
        notes.append(f"N4b (Leg {leg}): {'; '.join(why)}")
    docs = measures.get("documents") or {}
    n10: dict[str, Any] | None
    if "x_only_raised" in docs and "t_only_raised" in docs:
        n10 = n10_reading(rules, int(docs["x_only_raised"]), int(docs["t_only_raised"]))
    elif not not_a_reading:
        raise MG.Refused(
            "measures.json holds no documents/x_only_raised and t_only_raised (N10 cannot be read)"
        )
    elif "x_only_raised" in docs:
        notes.append("NOT A READING: N10 read with r_t = 0 (no documents/t_only_raised)")
        n10 = n10_reading(rules, int(docs["x_only_raised"]), 0)
    else:
        notes.append("NOT A READING: N10 not read (measures.json holds no documents/x_only_raised)")
        n10 = None
    if n10 is not None and n10["r_x"] and not n10["blocks"]:
        notes.append(
            f"N10 under its bar: {n10['r_x']} X-only raise(s), printed and restated in every relay"
        )
    dec = decide_s2(rules, harm, gain, run_level, wwords, n4b, n10)
    return {
        "schema": VERDICT_SCHEMA,
        "stage": "S2",
        "word": dec["word"],
        "card_word": card_word(rules, "S2", dec["word"]),
        "step": dec["step"],
        "firing": dec["firing"],
        "why": dec.get("why"),
        "per_pair": dec["per_pair"],
        "gain": dec["gain"],
        "gain_records": gain_records,
        "report_only": report_only,
        "x1_relay": dec.get("x1_relay"),
        "blind_not_blocking": dec.get("blind_not_blocking"),
        "x1_words": dec.get("x1_words"),
        "limits": [str(MG.get(rules, "rules", "G2", "limit"))],
        "h1_standing": str(MG.get(rules, "rules", "H1", "standing")),
        "gain_holds_en_ru": dec.get("gain_holds_en_ru"),
        "readings": harm,
        "window": {f"{k[0]}|{k[1]}|{k[2]}": w for k, w in sorted(wwords.items())},
        "run_level": run_level,
        "n4b": n4b,
        "n4b_why": n4b_why,
        "n10": n10,
        "runs": run_ids,
        "notes": notes,
        "of_record": not not_a_reading,
        "stamp": "NOT A READING" if not_a_reading else "of record",
    }


# ------------------------------------------------------------------------------------------------- S3
def l_reading(
    delta: Mapping[str, Any] | None, floor: Mapping[str, Any] | None, abs_min: float, harm_up: bool
) -> dict[str, Any]:
    """L1 / L2: the labelled paired difference X - T against margin = max(abs_min, far end of T's rep 0 - rep 1
    interval). ``harm_up``: L2 (a larger U share is harm); else L1 (a smaller accuracy is harm)."""
    if (
        not delta
        or delta.get("delta") is None
        or not floor
        or floor.get("lo") is None
        or floor.get("hi") is None
    ):
        return {"state": UNREADABLE}
    far = max(abs(float(floor["lo"])), abs(float(floor["hi"])))
    margin = max(abs_min, far)
    d = float(delta["delta"])
    harm = d > margin if harm_up else d < -margin
    return {
        "delta": delta.get("delta"),
        "margin": MG.rnd(margin),
        "state": FIRED if harm else CLEAR,
    }


def decide_m12(rules: Mapping[str, Any], m12: Mapping[str, Any]) -> dict[str, Any]:
    """M12's half of S3 (card 7.1): L3 gain, L4 ceiling, L5 name recall in en AND ru; L6 in zh / fa; N7."""
    l3_min = MG.number(rules, "rules", "L3", "min_difference")
    l5_max = MG.number(rules, "rules", "L5", "max_difference")
    l4_ceiling = MG.number(rules, "rules", "L4", "ceiling")
    l4_min = MG.number(rules, "rules", "L4", "entries_min")
    unres_max = MG.number(rules, "m12", "unresolved_max_share")
    cells, printed = MG.languages(rules, "cells"), MG.languages(rules, "printed")
    per: dict[str, Any] = {}
    nr: list[str] = []
    if (m12.get("known_answer") or {}).get("stop"):
        nr.append("N7: the round's known-answer units miss")
    bl = m12.get("by_language") or {}
    for lang in [*cells, *printed]:
        b = bl.get(lang) or {}
        rec: dict[str, Any] = {}
        share = b.get("unresolved_share")
        if share is None or float(share) > unres_max:
            # m12.no_reading_word: en / ru -> the stage is NO READING; zh / fa -> 'not read', no L6, word unmoved
            rec["why"] = f"unsure + UNRESOLVED share {share} over {unres_max:g} (or absent)"
            rec["state"] = "NO READING" if lang in cells else "not read"
            per[lang] = rec
            if lang in cells:
                nr.append(f"M12 {lang}: {rec['why']}")
            continue
        l3 = b.get("L3_diff") or {}
        l5 = b.get("L5_diff") or {}
        lh = b.get("LH") or {}
        rec["L3"] = (
            "gain"
            if l3.get("delta") is not None
            and float(l3["delta"]) >= l3_min
            and l3.get("lo") is not None
            and float(l3["lo"]) > 0
            else "no gain"
        )
        rec["L3_hi_below_0"] = l3.get("hi") is not None and float(l3["hi"]) < 0
        # m12.strict_map_print: L3 under the strict map (N only) and the share named only by the clause, no act
        l3s = (b.get("strict") or {}).get("L3_diff") or {}
        rec["L3_strict"] = (
            "gain"
            if l3s.get("delta") is not None
            and float(l3s["delta"]) >= l3_min
            and l3s.get("lo") is not None
            and float(l3s["lo"]) > 0
            else "no gain"
        )
        rec["x_named_names_only_by_clause"] = b.get("x_named_names_only_by_clause")
        if lh.get("n") is not None and float(lh["n"]) >= l4_min and lh.get("rate") is not None:
            rec["L4"] = "holds" if float(lh["rate"]) <= l4_ceiling else "over the ceiling"
        elif lang in cells:
            rec["L4"] = (
                "not read (under entries_min): M12's gain withheld, NO READING (rules.L4.unread)"
            )
        else:
            rec["L4"] = "not read"
        # L5: NR_T - NR_X over max_difference with the interval of NR_X - NR_T wholly below 0, i.e. the interval of
        # NR_T - NR_X (m12's L5_diff) wholly above 0 (rules.L5.interval_of, pinned verbatim)
        rec["L5"] = (
            "harm"
            if l5.get("delta") is not None
            and float(l5["delta"]) > l5_max
            and l5.get("lo") is not None
            and float(l5["lo"]) > 0
            else "no harm"
        )
        per[lang] = rec
    if nr:
        return {"word": "NO READING", "why": nr, "per_language": per}
    sighted_fail = any(
        per[lang]["L3"] != "gain"
        or per[lang]["L4"] == "over the ceiling"
        or per[lang]["L5"] != "no harm"
        for lang in cells
    )
    withheld = [lang for lang in cells if per[lang]["L4"].startswith("not read")]
    l6 = [
        lang
        for lang in printed
        if "state" not in per.get(lang, {})
        and (per[lang]["L5"] == "harm" or per[lang]["L3_hi_below_0"])
    ]
    by_clause = [
        lang for lang in cells if per[lang]["L3"] == "gain" and per[lang]["L3_strict"] != "gain"
    ]
    tail = {"per_language": per, "l3_only_by_clause": by_clause, "l4_withheld": withheld}
    if sighted_fail:
        return {"word": "NO GAIN", "l6": l6} | tail
    if withheld:
        # rules.L4.unread (r1.1): the gain reads NO READING, never S3 FAIL (an unread measure is never a no-gain)
        why = [f"L4 unread in {lang}: M12's gain withheld (rules.L4.unread)" for lang in withheld]
        return {"word": "NO READING", "why": why, "l6": l6} | tail
    if l6:
        return {"word": "MIXED", "l6": l6} | tail
    return {"word": "GAIN", "l6": []} | tail


def decide_s3(
    rules: Mapping[str, Any],
    s2: Mapping[str, Any],
    m12: Mapping[str, Any],
    labels_s: Mapping[str, Any] | None,
) -> dict[str, Any]:
    if s2["word"] != "PROCEED":
        raise MG.Refused(f"S2 reads {s2['word']}: the card ended at S2; S3 is not run")
    m = decide_m12(rules, m12)
    out: dict[str, Any] = {"m12": m}
    if m["word"] == "NO READING":
        return out | {"word": "NO READING", "why": m["why"]}
    if m["word"] in ("NO GAIN", "MIXED"):
        return out | {"word": "FAIL", "why": [f"M12 {m['word']}"]}
    # m12.strict_map_print: a PASS whose L3 holds only under the concept clause says so in its relay
    out["relay"] = [
        f"L3 holds only under the concept clause in {lang} (m12.strict_map_print)"
        for lang in m.get("l3_only_by_clause", [])
    ]
    if labels_s is None:
        return out | {"word": "M12 GAIN", "why": ["Leg S's labels follow (D#10.7)"]}
    cells, printed = MG.languages(rules, "cells"), MG.languages(rules, "printed")
    a_min = MG.number(rules, "figures", "S.reading_a_paired", "abs_min")
    b_min = MG.number(rules, "figures", "S.reading_b_paired", "abs_min")
    ls: dict[str, Any] = {}
    for lang in [*cells, *printed]:
        b = (labels_s.get("by_language") or {}).get(lang) or {}
        ls[lang] = {
            "L1": l_reading(b.get("A_delta"), b.get("A_floor"), a_min, False),
            "L2": l_reading(b.get("B_delta"), b.get("B_floor"), b_min, True),
        }
    out["leg_s"] = ls
    if any(ls[lang][r]["state"] == UNREADABLE for lang in cells for r in ("L1", "L2")):
        return out | {"word": "NO READING", "why": ["L1 / L2 unreadable in en or ru"]}
    harm = [f"{r}|{lang}" for lang in cells for r in ("L1", "L2") if ls[lang][r]["state"] == FIRED]
    l6 = [f"{r}|{lang}" for lang in printed for r in ("L1", "L2") if ls[lang][r]["state"] == FIRED]
    if harm or l6:
        return out | {"word": "FAIL", "why": harm + [f"L6:{x}" for x in l6]}
    return out | {"word": "PASS", "why": []}


# ------------------------------------------------------------------------------------------------- CLI
def _load(p: Path | None) -> dict[str, Any] | None:
    return None if p is None else json.loads(p.read_text(encoding="utf-8"))


def _s2_from_args(a: argparse.Namespace, rules: Mapping[str, Any]) -> dict[str, Any]:
    measures = _load(a.measures)
    assert measures is not None
    detail_path = a.detail or a.measures.with_name(f"{a.measures.stem}-detail.json")
    return build_s2(
        rules,
        measures=measures,
        detail=json.loads(detail_path.read_text(encoding="utf-8")),
        margins=json.loads(a.margins.read_text(encoding="utf-8")),
        margins_sha=MG.sha256_file(a.margins),
        bounds=json.loads(a.bounds.read_text(encoding="utf-8")),
        measures_s=_load(a.measures_s),
        window=_load(a.window),
        guards_rec=_load(a.guards),
        not_a_reading=a.not_a_reading,
        rules_sha=MG.rules_sha256(a.rules),
    )


def _line(out: Mapping[str, Any]) -> str:
    return (
        f"XP-VERDICT {out['stage']}: {out['word']} card {out['card_word']} step {out.get('step')} firing "
        f"{out.get('firing')} {out['stamp']}"
    )


def relay_lines(out: Mapping[str, Any]) -> list[str]:
    """The lines every relay carries beside the stage word: each step-1 cause (the window's own NO READING cause
    first, D-1385), a fired X1 (rules.X1.relay), an X-only raise under the N10 bar (no_reading.N10), the struck G2's
    limit (rules.G2.limit, D-1389) and S3's relay (m12.strict_map_print)."""
    lines: list[str] = []
    why = out.get("why")
    if isinstance(why, Mapping):
        lines += [
            f"  {nid}: {reason}" for nid, reasons in sorted(why.items()) for reason in reasons
        ]
    lines += [f"  NO READING, not blocking: {b}" for b in out.get("blind_not_blocking") or []]
    lines += [
        f"  X1 fired in {lang}: relayed as its cell's reading (rules.X1.relay)"
        for lang in out.get("x1_relay") or []
    ]
    lines += [f"  {n}" for n in out.get("notes") or [] if str(n).startswith("N10 under its bar")]
    lines += [f"  limit: {lim}" for lim in out.get("limits") or []]
    lines += [f"  {r}" for r in ((out.get("detail") or {}).get("relay") or [])]
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="xprompt.verdict", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("guards")
    g.add_argument("--runs", nargs="+", required=True, type=Path)
    g.add_argument("--replay", type=Path, default=None)
    g.add_argument("--out", required=True, type=Path)
    for name in ("s2", "s3"):
        p = sub.add_parser(name)
        p.add_argument("--measures", required=True, type=Path)
        p.add_argument("--detail", type=Path, default=None)
        p.add_argument("--measures-s", type=Path, default=None)
        p.add_argument("--bounds", required=True, type=Path)
        p.add_argument("--margins", required=True, type=Path)
        p.add_argument("--window", type=Path, default=None)
        p.add_argument("--guards", type=Path, default=None)
        p.add_argument("--rules", type=Path, default=MG.RULES_DEFAULT)
        p.add_argument("--out", required=True, type=Path)
        p.add_argument("--not-a-reading", action="store_true")
        if name == "s3":
            p.add_argument("--m12", required=True, type=Path)
            p.add_argument("--labels-s", type=Path, default=None)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "guards":
            out = guards([d.resolve() for d in a.runs], a.replay)
            MG.write_json(a.out, out)
            print(
                f"XP-GUARDS-OK out={a.out} N1={len(out['N1'])} N2={len(out['N2'])} N8={len(out['N8'])}"
            )
            return 0
        rules = MG.load_rules(a.rules)
        s2 = _s2_from_args(a, rules)
        if a.cmd == "s2":
            out = s2 | {"rules_sha256": MG.rules_sha256(a.rules)}
        else:
            m12 = json.loads(a.m12.read_text(encoding="utf-8"))
            _of_record(m12, "m12.json", a.not_a_reading, s2["notes"])
            s3 = decide_s3(rules, s2, m12, _load(a.labels_s))
            cw = (
                card_word(rules, "S3", s3["word"])
                if s3["word"] in ("PASS", "FAIL", "NO READING")
                else "none yet"
            )
            out = {
                "schema": VERDICT_SCHEMA,
                "stage": "S3",
                "word": s3["word"],
                "card_word": cw,
                "step": None,
                "firing": s3.get("why"),
                "s2": {"word": s2["word"], "step": s2["step"]},
                "detail": s3,
                "notes": s2["notes"],
                "of_record": s2["of_record"],
                "stamp": s2["stamp"],
                "rules_sha256": MG.rules_sha256(a.rules),
            }
    except (MG.Refused, OSError, ValueError, KeyError) as e:
        print(f"XP-VERDICT REFUSED: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    MG.write_json(a.out, out)
    print(_line(out))
    for line in relay_lines(out):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
