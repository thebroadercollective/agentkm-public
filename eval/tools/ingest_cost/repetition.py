"""OI-68 — how close legitimately repetitive text comes to ``repetition_detection.min_count``.

The guard is a **decode-time abort on the model's OUTPUT tokens**, and it is sent on BOTH
model-calling ingestion stages, with DIFFERENT pattern ceilings:

* ``[ocr]`` — ``max_pattern_size = 48``, ``min_pattern_size = 1``, ``min_count = 120``;
* ``[extraction]`` — ``max_pattern_size = 5``, ``min_count = 120``
  (``km.claims.extract`` sends it as a top-level body key, the same shape OCR forwards).

**The headline is the FIRE COUNT, not the headroom.** "Did the guard false-abort on legitimately
repetitive text?" has a direct observable in the store — a persisted
``stop_reason = 'repetition_detected'`` — and the headroom census is the supporting arithmetic
around it. This module computes the arithmetic; the fire counts come from bounded SQL in
``cli.py``.

**Populations, and which is a proxy.** For OCR the unit is the **PAGE**, because the page IS the
request the guard ran inside: ``/srv/km/derived/pagetext/<sha>/NNNN.json`` where ``source == 'ocr'``
(a native page never met the guard), whose ``markdown`` is the OCR output post-normalize. It is
bounded above by ``[ocr].max_tokens`` (4096, 8192 on escalate), which gives an ARITHMETIC ceiling on
any repeat count: ``count <= cap / pattern_size``. For extract, the raw response body is **not
stored** (``chunk_extractions`` keeps parsed claims plus ``group_meta``), so the only available
stand-in is the re-serialized claims payload, and every extract-side number here is labelled a PROXY.

**A unit the guard ABORTED measures the abort, not the text** — and the per-page artefact carries the
flag that says which is which. ``PageText`` persists ``ocr_runaway`` / ``ocr_runaway_reason`` /
``ocr_runaway_stop_reason`` (``src/km/ingest/pagetext.py``), so :func:`census` partitions on that
DIRECT carrier and reads "the closest legitimately repetitive text came to the bar" off the
``ocr_runaway = false`` partition.

⚠ The first cut of this module used ``count < min_count`` as the partition instead, and that
inverted the finding: the sub-threshold maximum it produced (119 of 120) sits entirely on ABORTED
pages — the abort truncates the 120th copy, so a flagged page reads 119. The count split survives
only as the FALLBACK for a population with no flag, and it says so in the output.

**Tokenizer honesty.** Whitespace/regex tokens are not the model's tokens. Readings are given in
both units, and the ``min_count`` semantics itself is UNPINNED: ``km.toml`` reads it as "a pattern
must recur 120 times" while ``km.common.llm`` reads it as "120 TOKENS", ``vllm`` is not importable
in this venv, and no vLLM tree exists on this host. Both readings are reported.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

#: The configurations OI-68 was read under, transcribed with their key paths. OI-1336 (session 147) replaced the [ocr]
#: one (it has a minimum pattern size, which this whitespace-token arithmetic does not model): the proof of the current
#: rule is tests/unit/ingest/test_ocr_loop_rule.py.
CONFIGS = {
    "ocr": {"key": "km.toml [ocr].repetition_detection", "max_pattern_size": 48, "min_count": 120},
    "extract": {
        "key": "km.toml [extraction].repetition_detection / km.claims.extract._EXT_DEFAULTS",
        "max_pattern_size": 5,
        "min_count": 120,
    },
}

#: `[ocr].max_tokens` and its escalated retry — the arithmetic ceiling on an OCR page's repeats.
OCR_TOKEN_CAPS = (4096, 8192)

_WORD = re.compile(r"\S+")


@dataclass(frozen=True)
class RepeatReading:
    """The longest contiguous repetition found in one unit of text."""

    pattern_size: int
    count: int
    tokens: int

    def as_dict(self) -> dict[str, Any]:
        return {"pattern_size": self.pattern_size, "count": self.count, "tokens": self.tokens}


def tokenize(text: str) -> list[str]:
    """Whitespace tokens. NOT the model's tokenizer — every reading says so out loud."""
    return _WORD.findall(text)


def max_contiguous_repeat(tokens: list[str], *, max_pattern_size: int) -> RepeatReading:
    """The largest ``count`` of any contiguous pattern repetition, for patterns up to N tokens.

    The guard aborts when a pattern of ``1..max_pattern_size`` tokens repeats ``min_count`` times
    back to back, so the quantity that matters is the maximum, over pattern sizes and positions,
    of the number of CONSECUTIVE copies. Complexity is O(len × max_pattern_size), which is fine
    for page-sized and payload-sized inputs and is unit-tested on hand-built repeats.
    """
    n = len(tokens)
    best = RepeatReading(pattern_size=0, count=0, tokens=n)
    for size in range(1, max_pattern_size + 1):
        if size > n:
            break
        i = 0
        while i + size <= n:
            count = 1
            j = i + size
            while j + size <= n and tokens[j : j + size] == tokens[i : i + size]:
                count += 1
                j += size
            if count > best.count:
                best = RepeatReading(pattern_size=size, count=count, tokens=n)
            # Skip past the run we just measured: a run of `count` copies cannot start a longer
            # run at any interior offset of the same pattern size.
            i += size * count if count > 1 else size
    return best


def headroom(reading: RepeatReading, *, min_count: int) -> dict[str, Any]:
    """How far the observed maximum sits below the abort threshold, under BOTH semantics.

    ``repeats`` reads ``min_count`` as "the pattern must recur N times" (``km.toml``'s reading);
    ``tokens`` reads it as "N output tokens inside the repeating run"
    (``km.common.llm``'s reading). The two differ by the pattern size, which is exactly why the
    row cannot be discharged with one number.
    """
    repeat_headroom = min_count - reading.count
    token_run = reading.count * reading.pattern_size
    return {
        "observed": reading.as_dict(),
        "semantics_repeats": {
            "reading": "min_count = the number of consecutive repetitions (km.toml:358)",
            "observed": reading.count,
            "threshold": min_count,
            "headroom": repeat_headroom,
            "fraction_of_threshold": round(reading.count / min_count, 4) if min_count else None,
        },
        "semantics_tokens": {
            "reading": "min_count = output TOKENS inside the run (src/km/common/llm.py:500)",
            "observed_tokens_in_run": token_run,
            "threshold": min_count,
            "headroom": min_count - token_run,
            "fraction_of_threshold": round(token_run / min_count, 4) if min_count else None,
        },
        "tokenizer_caveat": (
            "whitespace tokens, NOT the model's tokenizer — a subword tokenizer emits more tokens "
            "per line, so the token-semantics reading is a LOWER bound on the run's true length"
        ),
    }


def arithmetic_ceiling(*, token_cap: int, pattern_size: int) -> int:
    """``count <= cap / pattern_size`` — the most repeats an output of ``cap`` tokens can hold."""
    return token_cap // max(pattern_size, 1)


#: A unit the census scans: a label, its text, and — when the population carries one — the DIRECT
#: per-unit abort flag (`PageText.ocr_runaway`) plus its reason, for the partition.
Unit = tuple[str, str] | tuple[str, str, bool | None, str | None]


def _unpack(unit: Any) -> tuple[str, str, bool | None, str | None]:
    if len(unit) == 2:
        label, text = unit
        return str(label), str(text), None, None
    label, text, aborted, reason = unit
    return str(label), str(text), (None if aborted is None else bool(aborted)), reason


def census(
    units: list[Unit], *, population: str, max_pattern_size: int, min_count: int
) -> dict[str, Any]:
    """Scan the units and return the distribution, the partition and the top offenders.

    The reading OI-68 asks for — "how close does LEGITIMATELY repetitive text come to the bar" —
    is the maximum over the units the guard did **not** abort. Which units those are is read from
    the per-unit flag when the population carries one (`partition = "ocr_runaway flag"`), and only
    falls back to `count < min_count` when it does not (`partition = "count < min_count
    (FALLBACK — no per-unit flag)"`). The fallback is the weaker instrument and says so: on a
    population where the guard fires, the sub-threshold maximum is the abort's own signature.
    """
    readings: list[tuple[str, RepeatReading, bool | None, str | None]] = []
    for unit in units:
        label, text, aborted, reason = _unpack(unit)
        readings.append(
            (
                label,
                max_contiguous_repeat(tokenize(text), max_pattern_size=max_pattern_size),
                aborted,
                reason,
            )
        )
    counts = sorted((r.count for _, r, _, _ in readings), reverse=True)
    top = sorted(readings, key=lambda t: -t[1].count)[:15]
    worst = top[0][1] if top else RepeatReading(0, 0, 0)

    flagged = [t for t in readings if t[2] is not None]
    if flagged and len(flagged) == len(readings):
        partition = "ocr_runaway flag (the DIRECT per-unit carrier)"
        legit = [t for t in readings if not t[2]]
        aborted_units = [t for t in readings if t[2]]
    else:
        partition = "count < min_count (FALLBACK — the population carries no per-unit abort flag)"
        legit = [t for t in readings if t[1].count < min_count]
        aborted_units = [t for t in readings if t[1].count >= min_count]

    worst_legit = max((t[1] for t in legit), key=lambda r: r.count, default=RepeatReading(0, 0, 0))
    abort_counts = sorted({t[1].count for t in aborted_units}, reverse=True)
    return {
        "population": population,
        "n_units": len(readings),
        "max_pattern_size": max_pattern_size,
        "min_count": min_count,
        "max_repeat_count": counts[0] if counts else 0,
        "p99_repeat_count": counts[int(len(counts) * 0.01)] if counts else 0,
        "p50_repeat_count": counts[len(counts) // 2] if counts else 0,
        "units_at_or_above_threshold": sum(1 for c in counts if c >= min_count),
        "headroom_at_max": headroom(worst, min_count=min_count),
        "partition": partition,
        "n_units_not_aborted": len(legit),
        "n_units_aborted": len(aborted_units),
        "max_repeat_count_not_aborted": worst_legit.count,
        "headroom_at_max_not_aborted": headroom(worst_legit, min_count=min_count),
        "headroom_reading_note": (
            "THE READING is the maximum over units the guard did NOT abort. A unit it DID abort "
            "measures the abort: the run stops where the abort stopped it, which is why aborted "
            "pages cluster one or two repeats below min_count"
        ),
        "abort_signature": {
            "distinct_repeat_counts_on_aborted_units": abort_counts[:10],
            "reasons": sorted({str(t[3]) for t in aborted_units if t[3]}),
            "units_at_min_count_minus_one": sum(
                1 for t in aborted_units if t[1].count == min_count - 1
            ),
            "units_at_min_count": sum(1 for t in aborted_units if t[1].count == min_count),
        },
        "top_units": [
            {"label": label, **r.as_dict(), "aborted": aborted, "abort_reason": reason}
            for label, r, aborted, reason in top
        ],
        "top_units_not_aborted": [
            {"label": label, **r.as_dict()}
            for label, r, _, _ in sorted(legit, key=lambda t: -t[1].count)[:10]
        ],
    }
