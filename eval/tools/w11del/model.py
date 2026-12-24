"""Result and verdict records of the OI-1148 card, and its whole verdict rule (C0)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from w11del import FAIL, NOREAD, PASS, WAIT

VERDICT_PASS = "PASS"
VERDICT_FAIL = "FAIL"
VERDICT_NO_READING = "NO READING"
#: a run with ``--allow-contract-stubs``: its reads were made, but against stub values. Never a reading.
VERDICT_REHEARSAL = "REHEARSAL"

#: the tool's exit codes (cli): the three verdicts, then what is not a verdict at all
EXIT = {VERDICT_PASS: 0, VERDICT_FAIL: 1, VERDICT_NO_READING: 2, VERDICT_REHEARSAL: 3}
EXIT_REFUSED = 3
EXIT_TOOL_FAULT = 4


@dataclass(frozen=True)
class Result:
    """One read of the card. ``label`` is a fixed phrase: never an id, never text of the store. ``scope`` is the
    number of rows, files or things the read looked at (-1: the read has no such size); a PASS over ``scope == 0``
    read nothing and is listed on the SCOPE0 line (it "reads neither" for that rule: SENS.11)."""

    check: str
    status: str
    observed: int
    expected: int
    label: str
    scope: int = -1

    def line(self) -> str:
        size = f" scope={self.scope}" if self.scope >= 0 else ""
        return (
            f"CHECK {self.check} {self.status} observed={self.observed} expected={self.expected}{size}"
            f" :: {self.label}"
        )


def count_result(check: str, observed: int, expected: int, label: str, scope: int = -1) -> Result:
    """PASS when the count equals the expected count, else FAIL."""
    return Result(check, PASS if observed == expected else FAIL, observed, expected, label, scope)


def group_of(check: str) -> str:
    return check.split(".", 1)[0]


@dataclass(frozen=True)
class Verdict:
    verdict: str
    owed: int
    n_pass: int
    n_fail: int
    n_no_reading: int
    n_waiting: int
    failing: tuple[str, ...]
    unread: tuple[str, ...]
    scope0: tuple[str, ...] = ()
    stubs_allowed: bool = False

    def line(self, head: str) -> str:
        stubs = " stubs=allowed" if self.stubs_allowed else ""
        return (
            f"VERDICT {head}{stubs} verdict={self.verdict} owed={self.owed} pass={self.n_pass}"
            f" fail={self.n_fail} no_reading={self.n_no_reading} waiting={self.n_waiting}"
            f" scope0={len(self.scope0)}"
        )


def decide(
    results: Sequence[Result], owed_groups: Iterable[str], *, stubs_allowed: bool = False
) -> Verdict:
    """THE WHOLE VERDICT RULE (the card's C0).

    FAIL        any owed read is FAIL (the failing table / act is named by its check id).
    NO READING  no owed read is FAIL, and an owed read is NO-READING or WAITING, or an owed group printed no read
                at all (a group that could not be read is never a pass).
    PASS        every owed group printed at least one read and every owed read is PASS.
    REHEARSAL   what would have been PASS in a run that was allowed to read stub contract values: not a reading.
    """
    owed = sorted(set(owed_groups))
    mine = [r for r in results if group_of(r.check) in owed]
    seen = {group_of(r.check) for r in mine}
    missing = tuple(f"{g}.*" for g in owed if g not in seen)
    failing = tuple(sorted({r.check for r in mine if r.status == FAIL}))
    unread = tuple(sorted({r.check for r in mine if r.status in (NOREAD, WAIT)})) + missing
    n_wait = sum(1 for r in mine if r.status == WAIT)
    n_noread = sum(1 for r in mine if r.status == NOREAD) + len(missing)
    if failing:
        verdict = VERDICT_FAIL
    elif unread:
        verdict = VERDICT_NO_READING
    else:
        verdict = VERDICT_REHEARSAL if stubs_allowed else VERDICT_PASS
    return Verdict(
        verdict=verdict,
        owed=len(mine) + len(missing),
        n_pass=sum(1 for r in mine if r.status == PASS),
        n_fail=sum(1 for r in mine if r.status == FAIL),
        n_no_reading=n_noread,
        n_waiting=n_wait,
        failing=failing,
        unread=unread,
        scope0=tuple(sorted({r.check for r in mine if r.status == PASS and r.scope == 0})),
        stubs_allowed=stubs_allowed,
    )


def render(results: Sequence[Result], verdict: Verdict, head: str) -> str:
    """The report: one line a read, sorted by check id, the reads that looked at nothing, then the verdict line.
    Byte-deterministic for equal reads."""
    lines = [r.line() for r in sorted(results, key=lambda r: (r.check, r.label))]
    lines.append(f"SCOPE0 {len(verdict.scope0)} :: {','.join(verdict.scope0) or '-'}")
    lines.append(verdict.line(head))
    return "\n".join(lines) + "\n"
