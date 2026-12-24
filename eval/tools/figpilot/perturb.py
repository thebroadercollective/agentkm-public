"""The SYNTHETIC-error rule (plan PLAN.txt r4 section 4 "SYNTHETIC ERRORS"; fold r2 MINOR-2 + fold r3 MINOR-2). Report-only
(R-128-3): every twin is labelled SYNTHETIC in its key and in every report line, never in what a labeller or rater sees.

PINNED:
* SOURCES: Fable-CONFIRMED known-correct items only (J2 CONFIRM on a J1 MATCH_CORRECT), ONE twin per source; per modality
  n = min(20 - natural KW, confirmed KC); the first n eligible sources in sha256(item_key) order.
* MOVE: the value_raw's ONE number token -> token x (1 + d); unit / period / subject / every other character untouched.
  |d| from three buckets S [0.03, 0.10), M [0.10, 0.30), L [0.30, 1.00] in a round-robin over the sources (S, M, L, S, ...),
  sign -/+ at 1/2; each lower edge raised to 2 x REL_TOL when that is larger (it is not: 0.02 < 0.03). Draws from
  random.Random(f"{SEED}:{item_key}:{bucket}") so a source's twin does not depend on the rest of the pool.
* RENDER at the SOURCE token's precision (decimals, separators, grouping) — fold r3 MINOR-2.
* SOURCE EXCLUSIONS (counted by reason): no_number_token, multi_token (a range or several numbers), unparsed_token (outside
  the pinned grammar), zero, year_like (a year unit, or a bare 4-digit integer token 1800-2100 with no unit), interval
  (value_norm carries lo/hi).
* TWIN REFUSAL (counted by reason and bucket): the rendered token EQUALS the source token, or the rendered value lies
  WITHIN THE PINNED TRUTH TOLERANCE of the source (common.agrees), or it renders to zero -> retry in the NEXT bucket
  (S -> M -> L); refused in L -> the source is DROPPED (``dropped_after_L``) and the next eligible source is taken.
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass
from typing import Any

from figpilot import common as C

SEED = "figpilot-s128-synthetic-v1"
BUCKETS: tuple[tuple[str, float, float], ...] = (
    ("S", max(0.03, 2 * C.REL_TOL), 0.10),
    ("M", max(0.10, 2 * C.REL_TOL), 0.30),
    ("L", max(0.30, 2 * C.REL_TOL), 1.00),
)
YEAR_UNITS = frozenset(
    {"year", "years", "yr", "yrs", "y", "a", "г", "г.", "год", "года", "годы", "лет", "гг", "гг."}
)


@dataclass(frozen=True)
class Twin:
    source_key: str
    bucket: str
    d: float
    source_token: str
    twin_token: str
    value_raw: str


def exclusion(cand: dict[str, Any]) -> tuple[str | None, C.NumToken | None]:
    """``(reason, token)``: reason None = an eligible source."""
    vn = cand.get("value_norm")
    if isinstance(vn, dict) and ("lo" in vn or "hi" in vn):
        return "interval", None
    raw = (cand.get("claim") or {}).get("value_raw") or ""
    toks = C.number_tokens(raw)
    if not toks:
        return "no_number_token", None
    if len(toks) > 1:
        return "multi_token", None
    try:
        tok = C.parse_token(toks[0], cand.get("language") or "")
    except C.TokenError:
        return "unparsed_token", None
    if tok.value == 0:
        return "zero", None
    unit = ((cand.get("claim") or {}).get("unit") or "").strip().lower()
    if unit in YEAR_UNITS:
        return "year_like", None
    bare = toks[0].lstrip("-−+")
    if not unit and bare.isdigit() and len(bare) == 4 and 1800 <= int(bare) <= 2100:
        return "year_like", None
    return None, tok


def _try(
    tok: C.NumToken, bucket: tuple[str, float, float], key: str
) -> tuple[str, float, str | None]:
    name, lo, hi = bucket
    rng = random.Random(f"{SEED}:{key}:{name}")
    mag = rng.uniform(lo, hi)
    d = mag if rng.random() < 0.5 else -mag
    new = tok.value * (1 + d)
    out = C.render(new, tok)
    if out == tok.text:
        return out, d, f"equal_render_{name}"
    rendered = C.parse_token(out, "ru" if tok.dec_sep == "," else "en")
    if rendered.value == 0:
        return out, d, f"render_zero_{name}"
    if C.agrees(rendered, tok.value):
        return out, d, f"within_tol_{name}"
    return out, d, None


def make_twin(cand: dict[str, Any], start_bucket: int, refused: Counter[str]) -> Twin | None:
    reason, tok = exclusion(cand)
    if reason or tok is None:
        refused[f"excluded_{reason}"] += 1
        return None
    for b in BUCKETS[start_bucket:]:
        out, d, why = _try(tok, b, cand["item_key"])
        if why is None:
            raw = cand["claim"]["value_raw"]
            i = raw.find(tok.text)
            return Twin(
                cand["item_key"], b[0], d, tok.text, out, raw[:i] + out + raw[i + len(tok.text) :]
            )
        refused[why] += 1
    refused["dropped_after_L"] += 1
    return None


def build(
    confirmed_kc: list[dict[str, Any]], n_needed: int
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """One modality's synthetic twins: up to ``n_needed``, round-robin S/M/L over the eligible sources in sha256 order."""
    refused: Counter[str] = Counter()
    out: list[dict[str, Any]] = []
    pool = sorted(confirmed_kc, key=lambda c: C.sha256_hex(c["item_key"]))
    for cand in pool:
        if len(out) >= n_needed:
            break
        tw = make_twin(cand, len(out) % len(BUCKETS), refused)
        if tw is None:
            continue
        twin = dict(cand)
        twin["claim"] = dict(cand["claim"], value_raw=tw.value_raw)
        twin["item_key"] = f"synthetic:{cand['item_key']}"
        twin["item_id"] = C.item_id(cand["item_key"], salt="synthetic")
        twin["synthetic"] = True
        twin["source_item_key"] = cand["item_key"]
        twin["bucket"] = tw.bucket
        twin["d"] = round(tw.d, 6)
        out.append(twin)
    counts = {
        "n_needed": n_needed,
        "n_built": len(out),
        "pool": len(pool),
        **{f"bucket_{b[0]}": sum(t["bucket"] == b[0] for t in out) for b in BUCKETS},
        **{f"refused_{k}": v for k, v in sorted(refused.items())},
    }
    return out, counts


def n_synthetic(natural_kw: int, confirmed_kc: int) -> int:
    return max(0, min(20 - natural_kw, confirmed_kc))


def exclusion_census(pool: list[dict[str, Any]]) -> dict[str, int]:
    """The source-exclusion reasons over a WHOLE pool (printed whatever n is needed)."""
    c: Counter[str] = Counter()
    for cand in pool:
        reason, _tok = exclusion(cand)
        c[f"excluded_{reason}" if reason else "eligible"] += 1
    return dict(sorted(c.items()))
