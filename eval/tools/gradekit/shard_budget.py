#!/usr/bin/env python3
"""Lane SHARDFIX (session 136; owner R-136-69 after the third grader-overflow) — the SHARD-BUILDER RULE for every LLM grading /
rating kit whose grader is a stateless agent that READS its whole shard into one context.

Root cause (lanes/shardfix/REPORT.txt section 1; probes/rootcause.out): shards were sized by unit COUNT (A3D_SHARD_UNITS 26) while
the grader's capacity is its CONTEXT (tokens), and a unit's tokens vary ~10x (a cited-view answer is 0.7 KB to 140 KB); canaries
were placed by a uniform seeded shuffle, so an overflowing grader could stop before them; and nothing checked a shard's size before
the dispatch. The rule:

  (a) BYTE BUDGET   every shard's bytes (all its lines + the prompt + the rubric the grader must read) <= BYTE_BUDGET, derived from the
                    measured context ceiling with headroom (rootcause.out BUDGET-DERIVED). Units are packed by bytes (deterministic
                    first-fit-decreasing, then rebalanced); a unit over UNIT_CAP is ISOLATED (its shard holds it + the canaries only);
                    a unit that cannot fit even alone REFUSES (it needs a smaller view, never a silent partial).
  (b) CANARIES FIRST every canary line sits at the FRONT of its shard (positions 1..k, k = the shard's canaries), so a grader that
                    stops early has still graded its canaries; unit order after them stays the kit's seeded order.
  (c) PRE-FLIGHT    preflight() refuses a staged shard set that breaks (a) or (b) — the stager runs it BEFORE writing anything, and
                    every verify re-runs it on the written files.

Pure functions, no I/O beyond what the caller passes; stdlib only. CANONICAL copy for every future grading / rating kit
(claimvalue.kit.build_kit canaries_first, a1mn_kit stage / verify). eval/reports/session-136/a3drive/kit/shard_budget.py is the
A3-drive copy (that kit could not import a guarded path mid-drive); tests/unit/eval_tools/test_gradekit_shard_budget.py pins the two
equal.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

# ---- registered constants (lanes/shardfix/probes/rootcause.out, keys BUDGET-DERIVED / UNITCAP-DERIVED) ----
BYTE_BUDGET = 580_000  # bytes a grader reads per shard (lines + prompt + rubric); ~43 % of the smallest read-at-stop (1.35 MB)
UNIT_CAP = (
    290_000  # a unit over BYTE_BUDGET / 2 is isolated in its own shard (with the canaries only)
)


class BudgetRefused(ValueError):
    """A shard set (or a single unit) the rule refuses — never staged, never dispatched."""


def pack_by_bytes[T](
    items: Sequence[tuple[T, int]],
    *,
    budget: int = BYTE_BUDGET,
    unit_cap: int = UNIT_CAP,
    fixed: int = 0,
) -> list[list[T]]:
    """Pack ``items`` = (key, bytes) into the FEWEST bins whose member bytes + ``fixed`` (prompt + rubric + canary lines of one
    shard) stay <= ``budget``. Deterministic: first-fit-decreasing gives the bin count k, then a longest-processing-time pass
    re-balances into k bins (kept only if every bin still fits, else the FFD bins stand). An item over ``unit_cap`` gets a bin of
    its own; an item that cannot fit alone refuses. Ties break on input order. Returns bins of keys, each in input order."""
    room = budget - fixed
    if room <= 0:
        raise BudgetRefused(f"fixed bytes per shard ({fixed}) >= the budget ({budget})")
    idx = list(range(len(items)))
    for i in idx:
        if items[i][1] > room:
            raise BudgetRefused(
                f"unit #{i + 1} is {items[i][1]} bytes > the per-shard room {room} — it cannot be graded in one context"
            )
    big = [i for i in idx if items[i][1] > unit_cap]
    small = sorted((i for i in idx if items[i][1] <= unit_cap), key=lambda i: (-items[i][1], i))
    ffd: list[list[int]] = []
    tot: list[int] = []
    for i in small:
        j = next((j for j in range(len(ffd)) if tot[j] + items[i][1] <= room), None)
        if j is None:
            ffd.append([])
            tot.append(0)
            j = len(ffd) - 1
        ffd[j].append(i)
        tot[j] += items[i][1]
    k = len(ffd)
    bins = ffd
    if k > 1:
        lpt: list[list[int]] = [[] for _ in range(k)]
        lt = [0] * k
        for i in small:
            j = min(range(k), key=lambda j: (lt[j], j))
            lpt[j].append(i)
            lt[j] += items[i][1]
        if max(lt) <= room:
            bins = lpt
    out = [sorted(b) for b in bins if b] + [[i] for i in big]
    out.sort(key=lambda b: b[0])
    return [[items[i][0] for i in b] for b in out]


def canaries_first[T](lines: Sequence[T], is_canary: Callable[[T], bool]) -> list[T]:
    """Every canary to the front (their relative order kept), then every other line in its given order."""
    return [x for x in lines if is_canary(x)] + [x for x in lines if not is_canary(x)]


def preflight(
    shards: dict[str, Sequence[bytes]],
    is_canary: Callable[[bytes], bool],
    *,
    fixed: dict[str, int] | int = 0,
    budget: int = BYTE_BUDGET,
    unit_cap: int = UNIT_CAP,
    min_canaries: int = 1,
) -> list[str]:
    """Problems (empty = sound) of a shard set: bytes over budget, an over-cap unit sharing its shard with another unit, a canary
    not at the front, a shard with fewer than ``min_canaries`` canaries. ``fixed`` = prompt + rubric bytes (per shard or one value).
    A line's bytes include its newline."""
    p: list[str] = []
    for sid, lines in shards.items():
        fx = fixed[sid] if isinstance(fixed, dict) else fixed
        flags = [bool(is_canary(x)) for x in lines]
        total = sum(len(x) + 1 for x in lines) + fx
        if total > budget:
            p.append(f"shard {sid}: {total} bytes > budget {budget}")
        n_can = sum(flags)
        if n_can < min_canaries:
            p.append(f"shard {sid}: {n_can} canaries < {min_canaries}")
        if flags != sorted(flags, reverse=True):
            p.append(f"shard {sid}: a canary is not at the front (positions 1..{n_can})")
        units = [len(x) + 1 for x, c in zip(lines, flags, strict=True) if not c]
        if any(u > unit_cap for u in units) and len(units) > 1:
            p.append(
                f"shard {sid}: a unit over the cap {unit_cap} shares its shard with {len(units) - 1} other unit(s)"
            )
    return p
