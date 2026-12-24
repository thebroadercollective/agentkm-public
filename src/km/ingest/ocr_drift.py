"""OI-178 (a) — the INCREMENTING-DRIFT detector for OCR transcriptions.

Two of the fifteen image-confirmed runaway pages (session 24,
``docs/progress/session-24/oi178-runaway-confirmation.md`` §2 rows 3 and 9) are a failure
mode neither the vLLM scheduler's ``repetition_detection`` nor the client-side
``normalize.detect_degenerate`` guard can see, and they are **exactly** the two pages of
the fifteen that ended on ``finish_reason = "length"``:

* ``ukraine_ru_mariupol-battle-wikipedia`` p13 — one invented sentence looped under date
  headers marching 22 марта → 25 августа;
* ``energy_ru_renewables-wikipedia`` p7 — an invented sentence about a UN climate summit
  whose YEAR increments to 2066.

Neither is a repetition in the strict sense: consecutive units differ, so the scheduler's
n-gram breaker never fires, and the mutating counter keeps the zlib ratio well above
``_DEGEN_COMPRESSION_RATIO_MIN``. The page is stopped only by the decode cap, and the
runaway is then filed under the uninformative reason ``"length"`` — which a legitimately
long page also earns. This module names the mode instead.

**What it looks for.** A *unit* is a line, or a sentence inside a line. Each unit is
reduced to a SKELETON (every digit run and every month name replaced by a placeholder) plus
the ordered numeric FIELDS that were removed; month names become their month number, so a
Russian or English date is a pair of fields and not prose. Units whose skeletons are within
``skeleton_tolerance`` of each other (``difflib`` ratio) and which carry the same number of
fields form a cluster in document order. A cluster of at least ``min_cycles`` units is a
DRIFT when some field — or some ORDERED PAIR of fields read as a tuple, which is how a
(month, day) sequence survives its day resets — is strictly increasing across the cluster.

**Two arms, because the counter is not always in the loop.**

* ``self`` — the drifting units ARE the loop: they carry real prose (``min_alpha_chars``
  letters in the skeleton) and cover ``min_coverage`` of the page. Renewables p7.
* ``header`` — the counter sits in short structural lines (``### 22 марта``) that carry
  almost no letters, while the bulk of the page is one exactly-repeated block. This arm
  demands BOTH: the monotone cluster, and a dominant duplicate block repeated at least
  ``min_cycles`` times, carrying ``min_alpha_chars`` letters, the two together covering
  ``min_coverage`` of the page. Mariupol p13.

**What it must never claim** (each is a unit test): a numbered list — consecutive items
differ in prose, so they never cluster; a table of years — the rows carry too few letters
to be prose and there is no dominant duplicate block; and every CONSTANT repeat, which is
the class the scheduler already catches. Constancy is excluded by construction: the test is
*strict* increase, so ``2014`` ×119 and the AES S-box's ``0x00, …`` ×54 are silent here and
stay ``repetition_detected`` / ``length``.

**Known limit, stated rather than hidden.** A genuine table whose rows carry a long
identical prose column beside an incrementing year, occupying most of a page, is not
separable from a drift loop by this construction. No such page exists in the confirmed
fifteen or in the E6 session-69 leg; if one is ever found the answer is a wider unit, not a
looser threshold.

Thresholds are module constants and keyword arguments — deliberately NOT read from
``km.toml`` in this stage (the lane does not touch the on-disk config, D-IMPL-256's rule
that an identity-adjacent lever is km.toml-only does not apply to a diagnosis label).
"""

from __future__ import annotations

import difflib
import re
from dataclasses import asdict, dataclass

__all__ = [
    "DRIFT_MIN_ALPHA_CHARS",
    "DRIFT_MIN_COVERAGE",
    "DRIFT_MIN_CYCLES",
    "DRIFT_REASON",
    "DRIFT_SKELETON_TOLERANCE",
    "DriftVerdict",
    "detect",
]

#: The reason string this detector contributes to the ``ocr_runaway_reason`` vocabulary
#: (``km.ingest.pagetext.PageText``) and to the scorer's class table.
DRIFT_REASON = "incrementing_drift"

#: Minimum number of clustered units before a monotone counter is a LOOP rather than a
#: list. Six is the plan's floor (L4-B3); both confirmed pages run to 40+.
DRIFT_MIN_CYCLES = 6
#: 1 − ``difflib`` ratio. Units are the same skeleton up to this much edit distance, so a
#: loop that drops a word on some iterations still clusters.
DRIFT_SKELETON_TOLERANCE = 0.12
#: Letters (not digits, not punctuation) a skeleton must carry before it counts as prose.
DRIFT_MIN_ALPHA_CHARS = 24
#: Fraction of the page's non-space characters the loop must occupy.
DRIFT_MIN_COVERAGE = 0.30

#: Month names → month number. Russian nominative and genitive (the form a date header
#: uses), English full and three-letter. Case-folded at match time.
_MONTHS: dict[str, int] = {}
for _idx, _names in enumerate(
    (
        ("январь", "января", "january", "jan"),
        ("февраль", "февраля", "february", "feb"),
        ("март", "марта", "march", "mar"),
        ("апрель", "апреля", "april", "apr"),
        ("май", "мая", "may"),
        ("июнь", "июня", "june", "jun"),
        ("июль", "июля", "july", "jul"),
        ("август", "августа", "august", "aug"),
        ("сентябрь", "сентября", "september", "sep"),
        ("октябрь", "октября", "october", "oct"),
        ("ноябрь", "ноября", "november", "nov"),
        ("декабрь", "декабря", "december", "dec"),
    ),
    start=1,
):
    for _name in _names:
        _MONTHS[_name] = _idx

_FIELD_RE = re.compile(
    r"\d+|(?<![^\W\d_])(?:" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")(?![^\W\d_])",
    re.IGNORECASE,
)
#: A sentence break — but never after a DIGIT, or an ordinal marker (``1.``, ``2.``) would
#: become a unit of its own and a plain numbered list would look like a bare counter
#: sequence. Measured false positive: the E6 session-69 27B arm's ``e459fb1d3d4b-0001``.
_SENTENCE_SPLIT_RE = re.compile(r"(?<![0-9][.!?;])(?<=[.!?;])\s+")
_WS_RE = re.compile(r"\s+")
_PLACEHOLDER = "\x00"
#: A single unit longer than this is not a sentence; splitting it further would only
#: manufacture clusters, so it is kept whole.
_MAX_UNIT_CHARS = 4000
#: A digit run wider than this is not a counter — it is OCR garbage or a degenerate run.
#: Bounded well under Python's 4,300-digit ``int()`` conversion limit.
_MAX_FIELD_DIGITS = 18
#: The value every over-wide digit run takes. Constant by design (see ``_units``).
_OVERLONG_FIELD = -1

# --- cost fences. This runs INLINE in the ocr stage, once per page, on text an adversarial
# model wrote, so every loop below is bounded before it is correct. ``difflib`` is
# quadratic in skeleton length and the clustering is linear in the number of open groups;
# unfenced, a 22 kB page of 900 distinct long lines costs seconds of worker time for a
# verdict that the first few hundred units already determine.
#: Units past this many are not read. A loop that needs more than this to show itself is
#: not the mode this detects (both confirmed pages loop within the first 50 units).
_MAX_UNITS = 1500
#: Once this many distinct skeletons are open, no new group is started — a page with that
#: many distinct shapes is prose, not a loop, and further groups can only cost time.
_MAX_GROUPS = 250
#: Skeletons are compared on this prefix only, which bounds each ``difflib`` call.
_MAX_SKELETON_COMPARE = 300
#: Units are bucketed on (field count, this much of the skeleton) before any comparison.
_BUCKET_PREFIX = 12


@dataclass(frozen=True)
class DriftVerdict:
    """One page's incrementing-drift diagnosis. ``as_dict()`` is JSON-safe."""

    reason: str
    arm: str
    cycles: int
    first: int
    last: int
    skeleton: str
    coverage: float

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class _Unit:
    text: str
    skeleton: str
    fields: tuple[int, ...]


def _units(text: str) -> list[_Unit]:
    out: list[_Unit] = []
    for line in text.splitlines():
        pieces = _SENTENCE_SPLIT_RE.split(line) if len(line) <= _MAX_UNIT_CHARS else [line]
        for piece in pieces:
            stripped = piece.strip()
            if not stripped:
                continue
            fields: list[int] = []

            def _sub(match: re.Match[str], _f: list[int] = fields) -> str:
                token = match.group(0)
                if token[0].isdigit():
                    # Python refuses ``int()`` on a string of ≥ 4,300 digits
                    # (``sys.set_int_max_str_digits``), and a 5,000-digit run is precisely
                    # the ``normalize.detect_degenerate`` "repetition" shape this arm now
                    # runs BEFORE — so the crash was reachable from the ocr stage. Every
                    # over-wide run collapses to ONE sentinel, which makes such runs
                    # compare EQUAL and therefore never strictly increasing: the page falls
                    # through to the guard that owns it instead of raising.
                    _f.append(_OVERLONG_FIELD if len(token) > _MAX_FIELD_DIGITS else int(token))
                    return _PLACEHOLDER
                month = _MONTHS.get(token.casefold())
                if month is None:
                    # ``_FIELD_RE`` is IGNORECASE, so it matches spellings whose case-fold
                    # is not a key (Turkish dotted capital I folds to ``i`` + U+0307).
                    # Such a token is not a date field: leave it in the skeleton as prose.
                    return token
                _f.append(month)
                return _PLACEHOLDER

            skeleton = _WS_RE.sub(" ", _FIELD_RE.sub(_sub, stripped)).strip()
            out.append(_Unit(stripped, skeleton, tuple(fields)))
            if len(out) >= _MAX_UNITS:
                return out
    return out


def _alpha_chars(text: str) -> int:
    return sum(1 for ch in text if ch.isalpha())


def _strictly_increasing(values: list[tuple[int, ...]]) -> bool:
    return all(a < b for a, b in zip(values, values[1:], strict=False))


def _monotone_span(cluster: list[_Unit]) -> tuple[int, int] | None:
    """(first, last) of the field — or ordered field PAIR — that strictly increases."""
    n = len(cluster[0].fields)
    for i in range(n):
        column = [(u.fields[i],) for u in cluster]
        if _strictly_increasing(column):
            return column[0][0], column[-1][0]
    for i in range(n):
        for j in range(n):
            if i == j:
                continue
            pairs = [(u.fields[i], u.fields[j]) for u in cluster]
            if _strictly_increasing(pairs):
                # The LEADING field of the pair is the one that orders the sequence, so it
                # is the one the verdict reports. Reporting the trailing field instead
                # would print "22 → 5" for a march-to-august date march whose day count
                # resets — a span that reads backwards while the sequence marches forward.
                return pairs[0][0], pairs[-1][0]
    return None


def _bucket(unit: _Unit) -> tuple[int, str]:
    """Cheap exact key that a loop's units share and unrelated prose almost never does.

    Without it the clustering is (units x open groups) ``difflib`` calls — 8.5 s measured
    on a 392 kB page. The bucket makes the comparison local; the ``difflib`` ratio still
    decides membership INSIDE a bucket, so ``skeleton_tolerance`` keeps its meaning for
    every loop whose units agree on their opening — which a loop does by construction.
    """
    return len(unit.fields), unit.skeleton[:_BUCKET_PREFIX]


def _clusters(units: list[_Unit], tolerance: float, min_cycles: int) -> list[list[_Unit]]:
    """Greedy document-order clustering on (field count, skeleton similarity)."""
    groups: list[list[_Unit]] = []
    by_bucket: dict[tuple[int, str], list[list[_Unit]]] = {}
    for unit in units:
        if not unit.fields:
            continue
        bucket = by_bucket.setdefault(_bucket(unit), [])
        for group in bucket:
            if difflib.SequenceMatcher(
                None,
                group[0].skeleton[:_MAX_SKELETON_COMPARE],
                unit.skeleton[:_MAX_SKELETON_COMPARE],
            ).ratio() >= (1.0 - tolerance):
                group.append(unit)
                break
        else:
            if len(groups) < _MAX_GROUPS:
                group = [unit]
                groups.append(group)
                bucket.append(group)
    return [g for g in groups if len(g) >= min_cycles]


def _dominant_duplicate(units: list[_Unit], min_cycles: int, min_alpha: int) -> int:
    """Characters held by the most-repeated EXACT unit, if it repeats enough and is prose."""
    counts: dict[str, int] = {}
    for unit in units:
        key = _WS_RE.sub(" ", unit.text)
        counts[key] = counts.get(key, 0) + 1
    best = 0
    for key, count in counts.items():
        if count < min_cycles or _alpha_chars(key) < min_alpha:
            continue
        # Non-space characters, the same basis ``detect`` measures the page on — mixing the
        # two bases let a coverage read above 1.0.
        best = max(best, count * len(_WS_RE.sub("", key)))
    return best


def detect(
    text: str,
    *,
    min_cycles: int = DRIFT_MIN_CYCLES,
    skeleton_tolerance: float = DRIFT_SKELETON_TOLERANCE,
    min_alpha_chars: int = DRIFT_MIN_ALPHA_CHARS,
    min_coverage: float = DRIFT_MIN_COVERAGE,
) -> DriftVerdict | None:
    """Incrementing-drift verdict for one OCR transcription, or ``None``.

    Pure and cheap: two linear passes plus a greedy ``difflib`` clustering over the units
    that actually carry a number.

    Total on malformed input (unit-tested, review round 1): an over-wide digit run collapses
    to a constant sentinel rather than reaching ``int()``'s 4,300-digit limit, and a month
    spelling whose case-fold is not a registry key stays prose rather than raising
    ``KeyError``. The caller in ``km.ingest.ocr`` additionally treats any exception from
    here as "no drift", so a future bug in this module cannot fail an OCR page.
    """
    if not text or not text.strip():
        return None
    units = _units(text)
    if not units:
        return None
    total = sum(len(_WS_RE.sub("", u.text)) for u in units)
    if total <= 0:
        return None
    duplicate_chars = _dominant_duplicate(units, min_cycles, min_alpha_chars)
    best: DriftVerdict | None = None
    for cluster in _clusters(units, skeleton_tolerance, min_cycles):
        span = _monotone_span(cluster)
        if span is None:
            continue
        cluster_chars = sum(len(_WS_RE.sub("", u.text)) for u in cluster)
        if _alpha_chars(cluster[0].skeleton) >= min_alpha_chars:
            arm, covered = "self", cluster_chars
        else:
            arm, covered = "header", cluster_chars + duplicate_chars
            if duplicate_chars <= 0:
                continue
        coverage = min(covered / total, 1.0)
        if coverage < min_coverage:
            continue
        verdict = DriftVerdict(
            reason=DRIFT_REASON,
            arm=arm,
            cycles=len(cluster),
            first=span[0],
            last=span[1],
            skeleton=cluster[0].skeleton.replace(_PLACEHOLDER, "#")[:200],
            coverage=round(coverage, 4),
        )
        if best is None or verdict.cycles > best.cycles:
            best = verdict
    return best
