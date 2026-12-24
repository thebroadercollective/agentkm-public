"""The decide() contract the trial harnesses code against — a typed copy, taken by injection.

Copied from lane d3-plumb's DECIDE-SIGNATURE.md (eval/reports/session-142/lanes/d3-plumb/DECIDE-SIGNATURE.md) as it
stood at commit 583b7e51a on branch s142-d3-plumb, sections 2 to 5 and 7 to 9. That branch is not merged, so this
package imports nothing of the shared model client: the one module that binds the real client is a handoff patch
(handoff-patches/01-bind-real-client.patch of this lane's report folder) until deploy train T2 is on main. Until
then every harness here runs on whatever Plane it is handed — in this lane, a stub.

Each protocol states only what the harness reads. A real ``DecideResult`` / ``DecideAnswer`` / ``DecideReading`` /
``WidthReading`` satisfies it structurally (pyright checks that at the binding module).

What the harness relies on, and from which section of the signature:
  * section 3: one call = one state + a mapping of questions; the answers come back under exactly the asked ids;
    a missing diagnostic is None, never a default;
  * section 4: DecideUnavailable / DecideRejected / DecideResponseError are the request errors a reading counts
    (``request_errors``); DecideIdentityError (``identity_error``) voids a reading; a ValueError (a caller bug) and a
    job teardown propagate — the harness adds no retry of its own (the client's own attempts are the only ones);
  * section 5: the identity bracket checks the pin before its body and reads it again after, raising
    DecideIdentityError "changed" when the serve moved; the harness records ``pinned()`` at both ends;
  * section 7 and 9: the fan-out width comes from the resolver (decide_width): the tighter of the running
    dispatcher's cap and the configured cap; a requested width above it is refused BY THE RESOLVER, so the harness
    passes the request through it and never around it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol

#: where the signature was read (rule 2 of the wave-2 briefs: the input and the commit it was read at)
SIGNATURE_BRANCH = "s142-d3-plumb"
SIGNATURE_COMMIT = "583b7e51a"
SIGNATURE_PATH = "eval/reports/session-142/lanes/d3-plumb/DECIDE-SIGNATURE.md"

State = str | dict[str, Any] | list[Any]


class Question(Protocol):
    """A built question (section 2): its wire object, keys in a fixed order, options in the caller's."""

    def body(self) -> dict[str, Any]: ...


class Answer(Protocol):
    """One question's answer (section 3, DecideAnswer)."""

    @property
    def type(self) -> str: ...
    @property
    def probabilities(self) -> Mapping[str, float]: ...
    @property
    def confidence(self) -> float | None: ...
    @property
    def p_yes(self) -> float | None: ...
    @property
    def choice(self) -> str | None: ...
    @property
    def label_mass(self) -> float | None: ...
    @property
    def argmax_is_label(self) -> bool | None: ...


class Result(Protocol):
    """One call's result (section 3, DecideResult). ``wall_s`` is client wall time: never a latency of record."""

    @property
    def answers(self) -> Mapping[str, Answer]: ...
    @property
    def input_tokens(self) -> int | None: ...
    @property
    def wall_s(self) -> float: ...


class DecideFn(Protocol):
    """LLMClient.decide (section 3)."""

    def __call__(
        self,
        state: State,
        questions: Mapping[str, Any],
        *,
        read_timeout_s: float | None = None,
    ) -> Result: ...


class Identity(Protocol):
    """DecideIdentity (section 5): only its three pinned fields enter a record."""

    def pinned(self) -> dict[str, str | None]: ...


class Reading(Protocol):
    """DecideReading (section 5): the serve at the start of a reading and, once it ends, at its end."""

    @property
    def start(self) -> Identity: ...
    @property
    def end(self) -> Identity | None: ...


class Width(Protocol):
    """WidthReading (section 7): the width a driver runs at and where it came from."""

    @property
    def k(self) -> int: ...
    @property
    def source(self) -> str: ...
    @property
    def note(self) -> str: ...
    def as_dict(self) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Plane:
    """Everything a harness needs from the plane, injected.

    ``decide``: LLMClient.decide. ``bracket``: ``lambda: decide_reading(config)``. ``width``: ``lambda requested:
    decide_width(config, requested=requested)``. ``yesno`` / ``choice``: decide_yesno / decide_choice.
    ``request_errors``: (DecideUnavailable, DecideRejected, DecideResponseError). ``identity_error``:
    DecideIdentityError. ``unavailable_error``: DecideUnavailable — the request error that means the plane did not
    answer at all (not configured, not admitted, transport, 5xx, 408, 429); a run of them stops the leg (a dead
    engine is a pause, never a fault of the items: CLAUDE.md recurring mistake 13).
    """

    decide: DecideFn
    bracket: Callable[[], AbstractContextManager[Reading]]
    width: Callable[[int | None], Width]
    yesno: Callable[[str], Question]
    choice: Callable[[str, Mapping[str, str | None]], Question]
    request_errors: tuple[type[BaseException], ...]
    identity_error: type[BaseException]
    unavailable_error: type[BaseException]
