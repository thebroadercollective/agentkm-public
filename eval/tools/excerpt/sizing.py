"""Page-equivalent arithmetic and the seeded range rule `seeded-run-v1`.

THE RULE (unpaged text; `fit_run` drives it):
1. The parent is partitioned into indivisible blocks ("units"): paragraphs, headings, fences and
   tables for txt / md; the block-level children of the dominant container for html.
2. START. Candidate starts are the heading units plus the first unit (every unit, when the parent
   has no heading). A candidate is eligible when the text from it to the end is estimated to fill
   the budget. The start is `eligible[H mod len(eligible)]`, with H the first 8 bytes of
   sha256("seeded-run-v1" 0x1f parent-sha256 0x1f seed) read big-endian. No eligible candidate: the
   first unit.
3. END. Whole units are added while the estimate stays within the budget. If a section boundary
   lies inside that run at or above `min_fill` of the budget, the run ends at the LAST such
   boundary; otherwise it ends at the paragraph boundary reached.
4. FIT. The run is measured with the count of record (the project's dry chunker). Over the cap:
   the budget is scaled by cap / measured (times 0.99) and step 3 repeats from the same start,
   always at least one unit shorter. The cap is enforced on the measured count, never the estimate.
5. FLOOR. A fitted run that adds less than `MIN_USEFUL` of the cap to what surrounds it (the
   measured count less the frame's estimate) is refused (`excerpt-too-small`):
   the parent's structure left nothing worth cutting at the chosen start, and a stub is not an
   excerpt. An explicit range is the operator's own choice and has no floor.

html adds one step between 3 and 5 (`htmlcut`, "ENTERING A SECTION"): a section container that is
itself larger than the cap is entered and the rule runs among its blocks. Step 2 applies there
unchanged, so inside an entered section that has ONE heading (its own) the only start candidates
are that heading and the first block: every seed then gives the section's first blocks, and the
seed only chooses WHICH section. html excerpts therefore lean toward the beginnings of sections.

PDF: `cap` consecutive pages starting at page 1 + (H mod (pages - cap + 1)).
Same parent bytes, same seed, same rule, same tool configuration: the same excerpt bytes."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence

from .model import CAP_PE, RANGE_RULE, TOKENS_PER_PE, ExcerptRefused, Measurement, Run, Unit

#: The END rule's fill floor: snap back to a section boundary only if the run still holds this
#: share of the budget.
MIN_FILL = 0.5
#: The FLOOR rule: a seeded run must measure at least this share of the cap.
MIN_USEFUL = 0.25
_FIT_SAFETY = 0.99
_MAX_FIT_ROUNDS = 40


def check_min_fill(min_fill: object) -> float:
    """The END rule's fill floor as a number in [0, 1]; anything else is refused."""
    if (
        isinstance(min_fill, bool)
        or not isinstance(min_fill, int | float)
        or not (0.0 <= min_fill <= 1.0)  # a NaN fails both comparisons
    ):
        raise ExcerptRefused(
            "bad-min-fill", f"the fill floor {min_fill!r} is not a number from 0 to 1"
        )
    return float(min_fill)


def pe_of_tokens(tokens: int) -> float:
    return round(tokens / TOKENS_PER_PE, 3)


def cap_tokens(cap_pe: int) -> int:
    """The cap in chunk tokens. The ruled cap (R-142-30) can be lowered for a run, never raised."""
    if isinstance(cap_pe, bool) or not isinstance(cap_pe, int) or cap_pe < 1:
        raise ExcerptRefused("bad-cap", f"cap {cap_pe!r} is not a whole number of pe >= 1")
    if cap_pe > CAP_PE:
        raise ExcerptRefused(
            "cap-above-ruling", f"cap {cap_pe} pe is above the ruled {CAP_PE} pe (R-142-30)"
        )
    return cap_pe * TOKENS_PER_PE


def require_within_cap(tokens: int, cap_pe: int) -> None:
    limit = cap_tokens(cap_pe)
    if tokens > limit:
        raise ExcerptRefused(
            "over-cap",
            f"{tokens} chunk tokens = {pe_of_tokens(tokens)} pe is over the cap of {cap_pe} pe "
            f"({limit} tokens)",
        )


def seeded_index(parent_sha256: str, seed: str, n: int) -> int:
    """`H mod n` (see the module docstring). Depends on the rule name, the parent and the seed only."""
    if n < 1:
        raise ValueError("nothing to choose from")
    digest = hashlib.sha256(f"{RANGE_RULE}\x1f{parent_sha256}\x1f{seed}".encode()).digest()
    return int.from_bytes(digest[:8], "big") % n


def start_candidates(units: Sequence[Unit]) -> list[int]:
    heads = [i for i, u in enumerate(units) if u.section_start]
    if not heads:
        return list(range(len(units)))
    return sorted({0, *heads})


def choose_start(units: Sequence[Unit], *, avail_tokens: int, parent_sha256: str, seed: str) -> int:
    """Step 2 of the rule."""
    if not units:
        raise ExcerptRefused("no-boundaries", "the parent has no block to start from")
    after = [0] * (len(units) + 1)
    for i in range(len(units) - 1, -1, -1):
        after[i] = after[i + 1] + units[i].est_tokens
    candidates = start_candidates(units)
    eligible = [i for i in candidates if after[i] >= avail_tokens]
    if not eligible:
        return candidates[0]
    return eligible[seeded_index(parent_sha256, seed, len(eligible))]


def _boundary_name(units: Sequence[Unit], index: int) -> str:
    return "heading" if index >= len(units) or units[index].section_start else "paragraph"


def fit_end(
    units: Sequence[Unit],
    start: int,
    *,
    avail_tokens: int,
    min_fill: float = MIN_FILL,
    max_units: int | None = None,
) -> Run:
    """Step 3 of the rule. `max_units` bounds the run's length (the FIT step's "at least one
    unit shorter")."""
    total, end = 0, start
    limit = len(units) if max_units is None else min(len(units), start + max_units)
    while end < limit and total + units[end].est_tokens <= avail_tokens:
        total += units[end].est_tokens
        end += 1
    if end == start:
        raise ExcerptRefused(
            "unit-over-cap",
            f"the block at the chosen start (unit {start}, about {units[start].est_tokens} tokens) "
            f"does not fit {avail_tokens} tokens: no boundary inside it to cut at",
            blocked_unit=start,
        )
    snap_total, running, snap = 0, 0, None
    for j in range(start, end):
        running += units[j].est_tokens
        if _boundary_name(units, j + 1) == "heading" and running >= min_fill * avail_tokens:
            snap, snap_total = j + 1, running
    if snap is not None:
        end, total = snap, snap_total
    return Run(
        start=start,
        end=end,
        est_tokens=total,
        start_boundary="heading" if units[start].section_start else "paragraph",
        end_boundary=_boundary_name(units, end),
    )


def fit_run(
    units: Sequence[Unit],
    *,
    overhead_tokens: int,
    cap_pe: int,
    parent_sha256: str,
    seed: str,
    build: Callable[[Run], bytes],
    measure: Callable[[bytes], Measurement],
    min_fill: float = MIN_FILL,
) -> tuple[Run, bytes, Measurement, int]:
    """Steps 2 to 4: the run, its bytes, the measurement of record and the number of FIT rounds.

    `overhead_tokens` is the estimated size of what every excerpt of this parent carries besides
    the run (an html page's frame); `build` turns a run into excerpt bytes."""
    limit = cap_tokens(cap_pe)
    min_fill = check_min_fill(min_fill)
    budget = limit - overhead_tokens
    if budget <= 0:
        raise ExcerptRefused(
            "frame-over-cap",
            f"what surrounds the content (about {overhead_tokens} tokens) alone reaches the cap",
        )
    start = choose_start(units, avail_tokens=budget, parent_sha256=parent_sha256, seed=seed)
    max_units: int | None = None
    for rounds in range(1, _MAX_FIT_ROUNDS + 1):
        run = fit_end(units, start, avail_tokens=budget, min_fill=min_fill, max_units=max_units)
        data = build(run)
        measured = measure(data)
        if measured.chunk_tokens <= limit:
            own = measured.chunk_tokens - overhead_tokens
            if own < MIN_USEFUL * limit:
                raise ExcerptRefused(
                    "excerpt-too-small",
                    f"the run that fits ({run.end - run.start} unit(s) from unit {start}) adds about "
                    f"{pe_of_tokens(max(0, own))} pe to what surrounds it, under {MIN_USEFUL:.0%} of "
                    "the cap: the next block is too large to add and there is no boundary inside it",
                    blocked_unit=run.end if run.end < len(units) else None,
                )
            return run, data, measured, rounds
        if run.end - run.start <= 1:
            raise ExcerptRefused(
                "unit-over-cap",
                f"one block at unit {start} measures {measured.chunk_tokens} chunk tokens, over "
                f"the cap of {limit}: no boundary inside it to cut at",
                blocked_unit=start,
            )
        budget = max(1, int(budget * limit / measured.chunk_tokens * _FIT_SAFETY))
        max_units = run.end - run.start - 1
    raise ExcerptRefused("no-fit", f"no run fitted the cap in {_MAX_FIT_ROUNDS} rounds")
