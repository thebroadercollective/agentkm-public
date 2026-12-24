"""The per-endpoint verdict rule and its plain-language sentence (DESIGN §8.4; API-CONTRACT Compare).

Verdict of run A against reference B on one headline (``delta`` = mean per-unit A - B, raw units):

- either side carries a disqualifying (critical) issue -> ``disqualified``;
- the 95% CI is entirely on the good side of 0 AND |delta| exceeds the noise floor -> ``better``
  (``worse`` symmetrically). Without a calibrated noise floor only the CI condition applies, and the
  sentence says "noise floor not calibrated";
- otherwise ``no_difference``, and the sentence states the MDD the pack can detect.

"Good side" follows the metric's registry direction (every headline today is higher-is-better).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from kmeval.registry import Direction, Fmt

Verdict = Literal["better", "worse", "no_difference", "disqualified"]
LANGUAGE_NAMES = {"en": "English", "ru": "Russian", "zh": "Chinese"}


def verdict(
    delta: float,
    lo: float,
    hi: float,
    noise_floor: float | None,
    mdd: float | None,
    disqualified_a: Sequence[str] = (),
    disqualified_b: Sequence[str] = (),
    direction: Direction = "higher",
) -> Verdict:
    """better | worse | no_difference | disqualified for A vs B (see module doc). ``mdd`` is
    informational only (it never changes the verdict); it is accepted so callers pass one bundle."""
    del mdd
    if disqualified_a or disqualified_b:
        return "disqualified"
    sign = 1.0 if direction == "higher" else -1.0
    d, low, high = sign * delta, sign * lo, sign * hi
    if sign < 0:
        low, high = high, low
    floor = noise_floor if noise_floor is not None else 0.0
    if low > 0 and d > floor:
        return "better"
    if high < 0 and -d > floor:
        return "worse"
    return "no_difference"


def display_scale(fmt: Fmt) -> tuple[float, int]:
    """(multiplier, decimals) used to print a raw value of this registry format.

    ``score100`` values (unit scores, deltas, CIs, noise floor, MDD) are ALREADY on the 0..100 scale
    (API-CONTRACT v1.1 C2), so they print unscaled, exactly as the UI's ``fmtValue`` does; ``pct`` values
    are 0..1 fractions printed as percentage points."""
    return {
        "score100": (1.0, 1),
        "pct": (100.0, 1),
        "utility": (1.0, 2),
        "ratio": (1.0, 3),
        "count": (1.0, 0),
        "tokens": (1.0, 0),
    }[fmt]


def _num(x: float, fmt: Fmt, signed: bool = False) -> str:
    mult, dec = display_scale(fmt)
    v = x * mult
    if abs(v) < 0.5 * 10**-dec:
        v = 0.0  # never print "-0.0"
    return f"{v:+.{dec}f}" if signed else f"{v:.{dec}f}"


def _disq(name: str, ep: str, issues: Sequence[str]) -> str:
    return f"{name} is disqualified for {ep}: {', '.join(issues) or 'critical issue'}"


def sentence(
    v: Verdict,
    name_a: str,
    name_b: str,
    endpoint: str,
    metric_label: str,
    fmt: Fmt,
    delta: float | None,
    lo: float | None,
    hi: float | None,
    noise_floor: float | None,
    mdd: float | None,
    disqualified_a: Sequence[str] = (),
    disqualified_b: Sequence[str] = (),
    language: str | None = None,
) -> str:
    """The server-written verdict line, e.g.

    "Model A is better for km-generate: +7.4 [3.1, 11.8] Answer Quality; noise floor 2.0; MDD 5.5."

    ``disqualified_*`` items are pre-formatted issue tokens such as ``"A-FM ×2"``. ``language`` (en / ru /
    zh) scopes the line to one language ("... for km-generate in Russian: ...").
    """
    ep = f"km-{endpoint.removeprefix('km-')}"
    if language is not None and language != "all":
        ep = f"{ep} in {LANGUAGE_NAMES.get(language, language)}"
    if v == "disqualified":
        parts = []
        if disqualified_a:
            parts.append(_disq(name_a, ep, disqualified_a))
        if disqualified_b:
            parts.append(_disq(name_b, ep, disqualified_b))
        return "; ".join(parts) + "."
    nf = f"noise floor {_num(noise_floor, fmt)}" if noise_floor is not None else "noise floor not calibrated"
    if delta is None or lo is None or hi is None:
        est = f"no paired estimate of {metric_label}"
    else:
        est = f"{_num(delta, fmt, True)} [{_num(lo, fmt)}, {_num(hi, fmt)}] {metric_label}"
    if v == "better":
        head = f"{name_a} is better for {ep}"
    elif v == "worse":
        head = f"{name_a} is worse for {ep}"
    else:
        head = f"No difference detected between {name_a} and {name_b} for {ep}"
    if v == "no_difference":
        tail = f"this pack can detect >= {_num(mdd, fmt)} (MDD)" if mdd is not None else "MDD not calibrated"
    else:
        tail = f"MDD {_num(mdd, fmt)}" if mdd is not None else "MDD not calibrated"
    return f"{head}: {est}; {nf}; {tail}."


def disqualifier_tokens(counts: dict[str, int]) -> list[str]:
    """``{"A-FM": 2}`` -> ``["A-FM ×2"]`` (sorted by issue id)."""
    return [f"{k} ×{counts[k]}" for k in sorted(counts)]
