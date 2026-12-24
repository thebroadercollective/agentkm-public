"""OI-608 deterministic response analyzer (owner ruling R-122-37) — "oi608-ra@3".

ra@3 (R-128-7 (3), the controller's disposition of OI-608 Q3, unobjected per R-128-8; session-128 lane V1,
eval/reports/session-128/v1/) moves ONE threshold and changes nothing else: numeric_drift_nonzero_min 0.50 -> 0.40, so the
"one constant-step column + one constant column" shape (natural nz 1/2, which ra@2's floor EQUALLED — its verdict was
32-token block-alignment noise) is always a loop. ra@3 is NOT certified either: it replaces ra@2 under the same owner waiver
(figure_analyzer_validated.py) until the session-128 held-out test reads.

ra@2 (owner ruling R-126-3 step 2; session-126 lane eval/reports/session-126/oi608-improve/, Fable r1 review there) adds two
rules for an END-ANCHORED NUMERIC run and changes nothing else (the ra@1 -> ra@2 diff is the numeric branch, three new
THRESHOLDS keys, one helper, the version and this docstring). ra@1's numeric branch had ONE rule (a verbatim run of >= 480
tokens), so a digits-only counter loop and a short verbatim tick block cut at the cap were exempt. ra@2 is NOT certified by
a pre-registered (d): PREREG v1.1 pins ra@1, and its in-sample re-score reads INCONCLUSIVE-NONDISCRIMINATING by the set's
construction (RECOMMENDATION.txt section 4) — whether it is turned on is the owner's act, recorded in
figure_analyzer_validated.py.

ra@1 was moved from the session-122 prototype (eval/reports/session-122/analyzer/analyzer.py) by plan OI608WIRE section 1a with
no verdict-bearing change on the texts it was validated on. PURE: no model call, no file or network I/O, no global mutable state, no language-id model.
Removed against the prototype: the fastText lid feature, the ``use_lid`` / ``garbage_blocks`` switches (the garbage arm is
an ALERT only, the prototype's default), the ``dots_json`` kind and its text extractor (dots is out of scope, R-123-1),
and both asserts (the n-gram pass is written for a general n; the digit-normalised token copy is built PER TOKEN).

ONE KNOWN DIVERGENCE from the prototype, by design: the per-token dn normalises a hex literal that touches ``_`` or a Han
character as a whole token (``foo_0x1f`` -> per token ``0x0``; the prototype's whole-text pass gave ``0x0f``, because ``\b``
sees ``_`` / Han as word characters while the tokenizer has already split them off). Measured incidence: 0 of the 13,473
texts of the committed parity reading (eval/reports/session-123/oi608-parity/parity.out; the session-123 o608a branch
review's probe_dn.out), so 0 verdict effect there; the intended per-token result is pinned by
tests/unit/ingest/test_response_analyzer.py.

    analyze(text, kind, finish_reason) -> AnalyzerVerdict  (verdict, score, reasons, alerts, n_tokens, features)
    figure_cut_verdict(text, kind, finish_reason) -> the compact, timing-free mapping the figure stage stores

WHAT IT MEASURES (the construct): a model that has stopped transcribing and started looping keeps emitting token
n-grams it has already emitted. The core signal is ONLINE NOVELTY: for every word 4-gram, was it seen anywhere earlier
in the response? Two copies are measured:
    raw  -- words lower-cased                     (a verbatim loop has raw novelty ~ 0)
    dn   -- every digit run replaced by one "0"   (an incrementing-counter loop has dn novelty ~ 0 while raw stays high)
Novelty is averaged over 32-token blocks; the LONGEST RUN of consecutive low-novelty blocks is the candidate loop. A
real table of names + numbers keeps dn novelty high because the names are new; a run whose tokens carry almost no
letters can only be flagged on its RAW (verbatim) novelty, never on dn alone.

REASONS (D-IMPL-262 names with the same meaning; the verdict is stored in its own field, never in the OCR
runaway_reason vocabulary, so that closed set is not extended):
    repetition          -- verbatim / near-verbatim loop run, a verbatim numeric run, or one character repeated >= 100x
                           (ra@2: also an END-anchored numeric run of >= numeric_min_run_tail tokens whose LATER half is
                           verbatim — ``repetition:numeric_verbatim_tail``)
    incrementing_drift  -- loop run whose raw novelty is high but dn novelty ~ 0, with a constant numeric step
                           (ra@2: also an END-anchored numeric run of >= numeric_min_run_tail tokens whose numbers follow a
                           constant NON-ZERO step — ``incrementing_drift:numeric_counter_run``)
    low-entropy         -- the last 25% of characters compresses below 0.05
ALERTS (never block): duplicate_block (one duplicated block, fewer than min_repeats copies), garbage (symbol share).

IDENTITY: ANALYZER = "oi608-ra@3"; THRESHOLDS_SHA = sha256 of THRESHOLDS' canonical JSON. A threshold edit or any
verdict move is an ANALYZER_VERSION bump and a new pre-registered (d) (plan OI608WIRE sections 1b, 3, 4).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import zlib
from collections import Counter
from types import MappingProxyType
from typing import Any, Final, Literal, cast

from pydantic import BaseModel, ConfigDict

__all__ = [
    "ANALYZER",
    "ANALYZER_ID",
    "ANALYZER_VERSION",
    "KINDS",
    "THRESHOLDS",
    "THRESHOLDS_SHA",
    "AnalyzerVerdict",
    "analyze",
    "figure_cut_verdict",
]

ANALYZER_ID: Final = "oi608-ra"
ANALYZER_VERSION: Final = 3
ANALYZER: Final = f"{ANALYZER_ID}@{ANALYZER_VERSION}"

Kind = Literal["text", "figure", "ocr"]
KINDS: Final = ("text", "figure", "ocr")

# ---------------------------------------------------------------- thresholds (the prototype's values verbatim, plus ra@2's
# three numeric_* keys below, one of which ra@3 moved)
THRESHOLDS: Final = MappingProxyType(
    {
        "ngram": 4,  # word n-gram order for novelty
        "block": 32,  # tokens per novelty block
        "block_low": 0.20,  # a block is "redundant" when its online novelty is below this
        "min_run_tokens_tail": 160,  # a redundant run that reaches the END of the response: this long => loop
        "min_run_tokens_mid": 320,  # a redundant run anywhere else: this long ...
        "min_run_cov_mid": 0.25,  # ... AND covering this share of the tokens
        "alpha_min": 0.25,  # a run whose tokens carry letters below this share is "numeric"
        "numeric_raw_max": 0.05,  # a numeric run is flagged only if verbatim (raw novelty below this)
        "numeric_min_run": 480,  # ... and this long
        # ra@2 (lane oi608-improve): an END-ANCHORED numeric run (the shape of a cut-at-cap loop) is also flagged when
        #   (i) its LATER half is verbatim (raw novelty below numeric_raw_max) and it is >= numeric_min_run_tail long, or
        #   (ii) it is >= numeric_min_run_tail long and its numbers follow a constant NON-ZERO step (a counter), share
        #        >= numeric_drift_pred_min, with the non-zero-step share of those hits >= numeric_drift_nonzero_min.
        #   A constant column repeats with step 0; a counter moves. ra@3 (R-128-7 (3)): the floor 0.50 -> 0.40. ra@2's
        #   0.50 EQUALLED the natural nz (1/2) of a two-column "one constant-step column + one constant column"
        #   transcription, so that shape's verdict was decided by 32-token block alignment (Fable branch review r1
        #   MAJOR-1); at 0.40 it always blocks (the cheap mistake: no 4,096 retry). KNOWN LIMIT: 0.40 EQUALS the natural
        #   nz (2/5) of "two constant-step columns + three constant columns", whose verdict is now the alignment-dependent
        #   one (lane V1 probes/p01_nz_shapes.out; both pinned in tests/unit/ingest/test_response_analyzer_ra2.py).
        "numeric_min_run_tail": 160,
        "numeric_drift_pred_min": 0.90,
        "numeric_drift_nonzero_min": 0.40,
        # a dn-only run is a COUNTER loop only if this share of its numbers follows a constant step (the SHIPPED
        # value: revised from the a-priori 0.50 on the session-122 cut set, prototype REPORT.txt section 4)
        "drift_pred_min": 0.75,
        # a run is a LOOP only if it holds >= this many copies of its unit (run / lookback period); fewer = one
        # duplicated block -> alert "duplicate_block", not a block
        "min_repeats": 2.0,
        "drift_max_period": 32,  # numeric fields per cycle searched for the constant-step test
        "tail_zlib_min_chars": 512,  # char-level arm: the last 25% of chars, at least this long ...
        "tail_zlib_max": 0.05,  # ... compressing below this ratio (= normalize._DEGEN_COMPRESSION_RATIO_MIN)
        "char_run": 100,  # one character repeated this many times (= normalize._DEGEN_MAX_RUN)
        "garbage_share": 0.35,  # symbol share over text >= garbage_min_len (ALERT only)
        "garbage_min_len": 400,
    }
)
THRESHOLDS_SHA: Final = hashlib.sha256(
    json.dumps(dict(THRESHOLDS), sort_keys=True, separators=(",", ":")).encode("utf-8")
).hexdigest()

# the integer-valued thresholds, typed (the mapping's value type is int | float)
_NGRAM: Final = int(THRESHOLDS["ngram"])
_BLOCK: Final = int(THRESHOLDS["block"])
_DRIFT_MAX_PERIOD: Final = int(THRESHOLDS["drift_max_period"])
_CHAR_RUN: Final = int(THRESHOLDS["char_run"])

_HAN = "㐀-䶿一-鿿豈-﫿぀-ヿ가-힯"
_TOKEN_RE = re.compile(rf"[{_HAN}]|[^\W_{_HAN}]+", re.UNICODE)
_DIGITS_RE = re.compile(r"\d+")
_CHAR_RUN_RE = re.compile(rf"(\S)\1{{{_CHAR_RUN - 1},}}")  # whitespace runs are layout, not a loop
_TAG_RE = re.compile(r"</?[a-z][a-z0-9]{0,10}(?:\s[^<>]{0,200})?/?>")
_HEX_RE = re.compile(r"\b0x[0-9a-f]+\b")
_NUM_RE = re.compile(r"\b0x[0-9a-f]+\b|\d+")
_LATIN_RE = re.compile(r"[a-z]")
_CYR_RE = re.compile(r"[Ѐ-ӿ]")
_SYMBOL_RE = re.compile(r"[^\w\s.,;:!?()\[\]{}<>\"'«»“”„‘’\-–—/\\|*#%+=&@$€£°§№…·•^~`]")


class AnalyzerVerdict(BaseModel):
    """The full verdict. ``features`` is diagnostic only and never enters the compact seam mapping."""

    model_config = ConfigDict(frozen=True)

    verdict: Literal["approve", "block"]
    score: float
    reasons: tuple[str, ...]
    alerts: tuple[str, ...]
    n_tokens: int
    features: dict[str, Any]


def _normalise_token(tok: str) -> str:
    """One token's digit-normalised form: hex literals -> 0x0, every digit run -> 0."""
    return _DIGITS_RE.sub("0", _HEX_RE.sub("0x0", tok))


def _tokenise(low: str) -> tuple[list[tuple[int, int]], list[str], list[str]]:
    """THE tokenisation analyze() uses: (spans, raw, dn) over the lower-cased, tag-stripped text. dn is built per token,
    so len(dn) == len(raw) by construction."""
    spans = [m.span() for m in _TOKEN_RE.finditer(low)]
    raw = [low[a:b] for a, b in spans]
    return spans, raw, [_normalise_token(t) for t in raw]


def _tokens(text: str) -> tuple[list[str], list[str]]:
    """(raw, dn) for one text through the same path analyze() takes (tag strip + lower-case, then _tokenise)."""
    _spans, raw, dn = _tokenise(_TAG_RE.sub(" ", text.lower()))
    return raw, dn


def _novelty_seq(toks: list[str], n: int, back: list[int] | None = None) -> list[int]:
    """1 where the n-gram ENDING at token i was never seen before, else 0 (first n-1 tokens: 1).
    If ``back`` is given it receives, per token, the distance to the previous occurrence (0 = novel)."""
    head = min(len(toks), n - 1)
    out = [1] * head
    grams = zip(*(toks[k:] for k in range(n)), strict=False)
    if back is None:
        seen: set[tuple[str, ...]] = set()
        for g in grams:
            if g in seen:
                out.append(0)
            else:
                seen.add(g)
                out.append(1)
        return out
    last: dict[tuple[str, ...], int] = {}
    back.extend([0] * head)
    for i, g in enumerate(grams, n - 1):
        j = last.get(g)
        last[g] = i
        if j is None:
            out.append(1)
            back.append(0)
        else:
            out.append(0)
            back.append(i - j)
    return out


def _blocks(seq: list[int], b: int) -> list[float]:
    return [
        sum(seq[i : i + b]) / len(seq[i : i + b])
        for i in range(0, len(seq), b)
        if len(seq[i : i + b]) >= b // 2
    ]


def _longest_low_run(blocks: list[float], low: float) -> tuple[int, int]:
    """(start_block, length_in_blocks) of the longest run of blocks < low (ties: the LATEST)."""
    best_s = best_l = 0
    s: int | None = None
    for i, v in enumerate([*blocks, 1.0]):
        if v < low:
            if s is None:
                s = i
        elif s is not None:
            if i - s >= best_l:
                best_s, best_l = s, i - s
            s = None
    return best_s, best_l


def _line_feats(dn_text: str) -> dict[str, Any]:
    """Line features on the lower-cased, digit-normalised text (diagnostic only)."""
    lines = [ln.strip() for ln in dn_text.splitlines() if ln.strip()]
    if not lines:
        return {
            "lines": 0,
            "line_dup_ratio": 0.0,
            "line_period": 0,
            "line_period_match": 0.0,
            "fuzzy_line_period": 0,
            "fuzzy_line_jaccard": 0.0,
        }
    seen: set[str] = set()
    dup = 0
    for ln in lines:
        if ln in seen:
            dup += 1
        seen.add(ln)
    best_fp, best_fj = 0, 0.0
    tail_sets = [set(ln.split()) for ln in lines[max(len(lines) // 2, len(lines) - 400) :]]
    if len(tail_sets) >= 12:
        for p_ in range(1, min(16, len(tail_sets) // 3) + 1):
            js = [
                len(a & b) / len(a | b)
                for a, b in zip(tail_sets[p_:], tail_sets[:-p_], strict=False)
                if a | b
            ]
            j = sum(js) / len(js) if js else 0.0
            if j > best_fj + 1e-9:
                best_fp, best_fj = p_, j
    tail = lines[max(len(lines) // 2, len(lines) - 400) :]
    best_p, best_m = 0, 0.0
    if len(tail) >= 8:
        for p in range(1, min(64, len(tail) // 2) + 1):
            m = sum(map(str.__eq__, tail[p:], tail)) / (len(tail) - p)
            if m > best_m + 1e-9:
                best_p, best_m = p, m
    return {
        "lines": len(lines),
        "line_dup_ratio": round(dup / len(lines), 4),
        "line_period": best_p,
        "line_period_match": round(best_m, 4),
        "fuzzy_line_period": best_fp,
        "fuzzy_line_jaccard": round(best_fj, 4),
    }


def _step_predictability(nums: list[int], max_p: int) -> tuple[float, int]:
    """Best share (over periods p) of numbers x_i with x_i - x_{i-p} == x_{i-p} - x_{i-2p} (constant step, 0 included).
    A counter loop scores ~1; a real table's irregular values score low."""
    best, best_p = 0.0, 0
    m = len(nums)
    for p in range(1, max_p + 1):
        if m < 3 * p + 3:
            break
        hits = sum(
            1 for i in range(2 * p, m) if nums[i] - nums[i - p] == nums[i - p] - nums[i - 2 * p]
        )
        share = hits / (m - 2 * p)
        if share > best + 1e-9:
            best, best_p = share, p
    return best, best_p


def _step_predictability_nz(nums: list[int], max_p: int) -> tuple[float, int, float]:
    """ra@2: _step_predictability plus, at the best period, the share of the constant-step hits whose step is NON-ZERO
    (a constant column repeats with step 0; a counter moves).

    LOCKSTEP: the hit predicate below must stay the one ``_step_predictability`` counts at that period (pinned by
    tests/unit/ingest/test_response_analyzer_ra2.py::test_step_predictability_nz_is_in_lockstep); it recomputes the hits
    once more at the best period (O(n), negligible)."""
    best, best_p = _step_predictability(nums, max_p)
    if not best_p:
        return best, best_p, 0.0
    p = best_p
    hits = [
        nums[i] - nums[i - p]
        for i in range(2 * p, len(nums))
        if nums[i] - nums[i - p] == nums[i - p] - nums[i - 2 * p]
    ]
    nz = sum(1 for d in hits if d != 0) / len(hits) if hits else 0.0
    return best, best_p, nz


def _entropy(toks: list[str]) -> float:
    if not toks:
        return 0.0
    c = Counter(toks)
    n = len(toks)
    return -sum(v / n * math.log2(v / n) for v in c.values())


def _num_value(x: str) -> int:
    return int(x[2:][:15], 16) if x.startswith("0x") else int(x[:18])


def analyze(text: str, kind: Kind = "text", finish_reason: str | None = None) -> AnalyzerVerdict:
    """The full verdict for one response. ``finish_reason`` is accepted for the seam's signature and does not move
    the verdict (the prototype's contract). An unknown ``kind`` raises ValueError."""
    del finish_reason  # carried by the caller's record, never a verdict input
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    T = THRESHOLDS
    text = text or ""
    feats: dict[str, Any] = {"kind": kind, "n_chars": len(text)}
    reasons: list[str] = []
    alerts: list[str] = []

    # --- char-run arm (the detect_degenerate "repetition" shape; word tokens cannot see dot leaders)
    m_run = _CHAR_RUN_RE.search(text)
    lcr = len(m_run.group(0)) if m_run else 0
    feats["longest_char_run"] = lcr
    if lcr >= T["char_run"]:
        reasons.append(f"repetition:char_run={lcr}")

    # markup is structure, not content: HTML tags become spaces before tokenising
    low = _TAG_RE.sub(" ", text.lower())
    spans, raw, dn = _tokenise(low)  # per token: a digit run stays inside its token
    dn_text = _DIGITS_RE.sub("0", _HEX_RE.sub("0x0", low))  # line features only
    alpha = [0 if t.isdigit() else 1 for t in raw]  # a token is letter-bearing unless all digits
    n = len(raw)
    feats["n_tokens"] = n
    feats["token_entropy"] = round(_entropy(dn), 3)
    feats.update(_line_feats(dn_text))

    score = 0.0
    block = _BLOCK
    if n >= block * 2:
        back: list[int] = []
        nov_dn = _novelty_seq(dn, _NGRAM, back)
        nov_raw = _novelty_seq(raw, _NGRAM)
        bdn = _blocks(nov_dn, block)
        braw = _blocks(nov_raw, block)
        balpha = _blocks(alpha, block)
        nb = len(bdn)
        # tail novelty: last 25% of tokens (>= 2 blocks)
        tb = max(2, nb // 4)
        feats["tail_nov_dn"] = round(sum(bdn[-tb:]) / tb, 4)
        feats["tail_nov_raw"] = round(sum(braw[-tb:]) / tb, 4)
        feats["head_nov_dn"] = round(sum(bdn[:-tb]) / max(1, nb - tb), 4) if nb > tb else None
        # longest run of redundant (dn) blocks
        s, L = _longest_low_run(bdn, T["block_low"])
        run_tokens = L * block
        at_end = L > 0 and s + L == nb
        feats.update(
            run_tokens=run_tokens,
            run_cov=round(run_tokens / n, 4),
            run_at_end=at_end,
            run_start_frac=round(s * block / n, 4) if L else None,
        )
        if L:
            r_raw = sum(braw[s : s + L]) / L
            r_alpha = sum(balpha[s : s + L]) / L
            feats["run_nov_raw"] = round(r_raw, 4)
            feats["run_nov_dn"] = round(sum(bdn[s : s + L]) / L, 4)
            feats["run_alpha"] = round(r_alpha, 4)
            lb = sorted(x for x in back[s * block : (s + L) * block] if x)
            period = lb[len(lb) // 2] if lb else run_tokens
            repeats = run_tokens / max(1, period)
            feats.update(run_period_tokens=period, run_repeats=round(repeats, 2))
            long_enough = (at_end and run_tokens >= T["min_run_tokens_tail"]) or (
                run_tokens >= T["min_run_tokens_mid"] and run_tokens / n >= T["min_run_cov_mid"]
            )
            if long_enough and repeats < T["min_repeats"]:
                alerts.append(f"duplicate_block:run={run_tokens}tok,repeats={repeats:.1f}")
            elif long_enough:
                if r_alpha < T["alpha_min"]:
                    h = s + L // 2
                    r_raw2n = sum(braw[h : s + L]) / max(1, s + L - h)
                    a = spans[s * block][0]
                    b = spans[min(n, (s + L) * block) - 1][1]
                    nums = [_num_value(x) for x in _NUM_RE.findall(low[a:b])]
                    pred, per, nz = _step_predictability_nz(nums, _DRIFT_MAX_PERIOD)
                    feats.update(
                        run_nov_raw_late=round(r_raw2n, 4),
                        run_numbers=len(nums),
                        run_step_pred=round(pred, 4),
                        run_step_period=per,
                        run_step_nonzero=round(nz, 4),
                    )
                    tail_ok = at_end and run_tokens >= T["numeric_min_run_tail"]
                    if r_raw < T["numeric_raw_max"] and run_tokens >= T["numeric_min_run"]:
                        reasons.append(f"repetition:numeric_verbatim_run={run_tokens}")
                    elif tail_ok and r_raw2n < T["numeric_raw_max"]:
                        reasons.append(f"repetition:numeric_verbatim_tail={run_tokens}tok")
                    elif (
                        tail_ok
                        and pred >= T["numeric_drift_pred_min"]
                        and nz >= T["numeric_drift_nonzero_min"]
                    ):
                        reasons.append(
                            f"incrementing_drift:numeric_counter_run={run_tokens}tok@end,step_pred={pred:.2f}"
                        )
                    else:
                        feats["numeric_run_exempt"] = True
                else:
                    # classify on the LATER half of the run (the loop proper; its first cycle is novel)
                    h = s + L // 2
                    r_raw2 = sum(braw[h : s + L]) / max(1, s + L - h)
                    feats["run_nov_raw_late"] = round(r_raw2, 4)
                    where = "end" if at_end else "mid"
                    if r_raw2 < T["block_low"]:
                        reasons.append(f"repetition:loop_run={run_tokens}tok@{where}")
                    else:
                        a = spans[s * block][0]
                        b = spans[min(n, (s + L) * block) - 1][1]
                        nums = [_num_value(x) for x in _NUM_RE.findall(low[a:b])]
                        pred, per = _step_predictability(nums, _DRIFT_MAX_PERIOD)
                        feats.update(
                            run_numbers=len(nums), run_step_pred=round(pred, 4), run_step_period=per
                        )
                        if pred >= T["drift_pred_min"]:
                            reasons.append(
                                f"incrementing_drift:counter_run={run_tokens}tok@{where},step_pred={pred:.2f}"
                            )
                        else:
                            feats["irregular_numbers_exempt"] = True
        # continuous score: redundancy of the worse of tail / run, scaled by how long the run is
        tail_red = 1.0 - feats["tail_nov_dn"]
        run_red = (1.0 - feats.get("run_nov_dn", 1.0)) * min(
            1.0, run_tokens / T["min_run_tokens_tail"]
        )
        exempt = (
            feats.get("numeric_run_exempt")
            or feats.get("irregular_numbers_exempt")
            or feats.get("run_repeats", 99) < T["min_repeats"]
        )
        score = max(tail_red, run_red) * (0.5 if exempt else 1.0)
        # conditional compression of the tail given the head (diagnostic only)
        cut = int(len(text) * 0.75)
        head_b, all_b = text[:cut].encode(), text.encode()
        if len(all_b) - len(head_b) >= 256:
            feats["tail_cond_zlib"] = round(
                (len(zlib.compress(all_b[-65536:], 6)) - len(zlib.compress(head_b[-49152:], 6)))
                / max(1, len(all_b) - len(head_b)),
                4,
            )

    # --- char-level tail compression (catches loops of non-word units, e.g. `___ ___ ___`)
    tl = len(text) // 4
    if tl >= T["tail_zlib_min_chars"]:
        tb_ = text[-tl:].encode()
        ratio = len(zlib.compress(tb_, 6)) / len(tb_)
        feats["tail_zlib_ratio"] = round(ratio, 4)
        if ratio < T["tail_zlib_max"]:
            reasons.append(f"low-entropy:tail_zlib={ratio:.3f}")

    # --- garbage arm (character level; ALERT only)
    if len(text) >= T["garbage_min_len"]:
        nonspace = len("".join(text.split()))
        sym = len(_SYMBOL_RE.findall(text))
        feats["symbol_share"] = round(sym / max(1, nonspace), 4)
        mixed = sum(1 for t in raw if not t.isascii() and _LATIN_RE.search(t) and _CYR_RE.search(t))
        feats["script_mixed_token_share"] = round(mixed / max(1, n), 4)
        if feats["symbol_share"] >= T["garbage_share"]:
            alerts.append(f"garbage:symbol_share={feats['symbol_share']}")

    if alerts:
        feats["alerts"] = list(
            alerts
        )  # the prototype's features shape: the key only when an alert fired
    if reasons:
        score = max(score, 0.9)
    return AnalyzerVerdict(
        verdict="block" if reasons else "approve",
        score=round(min(1.0, score), 4),
        reasons=tuple(reasons),
        alerts=tuple(alerts),
        n_tokens=n,
        features=feats,
    )


def figure_cut_verdict(text: str, kind: str, finish_reason: str | None) -> dict[str, Any]:
    """The compact mapping the figure stage's seam stores (plan OI608WIRE 1a): no timing, no features.

    CLOSED VALUE SET: "verdict" is always "approve" or "block". ANY exception inside the analyzer returns
    {"verdict": "block", "error": <exception class name>, "analyzer", "thresholds_sha"} -- no message text, no
    traceback; an error is carried by the presence of the "error" KEY, never by a third verdict value."""
    try:
        v = analyze(
            text, kind=cast(Kind, kind), finish_reason=finish_reason
        )  # kind is checked inside analyze
        return {
            "verdict": v.verdict,
            "analyzer": ANALYZER,
            "thresholds_sha": THRESHOLDS_SHA,
            "reasons": list(v.reasons),
            "alerts": list(v.alerts),
            "score": v.score,
            "n_tokens": v.n_tokens,
        }
    except Exception as exc:  # noqa: BLE001 -- a validator never raises; the closed set carries the failure
        return {
            "verdict": "block",
            "error": type(exc).__name__,
            "analyzer": ANALYZER,
            "thresholds_sha": THRESHOLDS_SHA,
        }
