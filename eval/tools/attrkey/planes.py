"""What the model legs need from the model plane, as one injected value. No model client is imported here.

A leg (:mod:`attrkey.legs`) runs on whatever :class:`Planes` it is handed: the real one (:mod:`attrkey.bind`, the
one module of this package that reaches a model client) or a stub (the tests and the dry run). The d3 leg takes the
d3 trial harness's own contract, :class:`d3trials.contract.Plane`, unchanged (REV.03: one contract for decide()).

THE FOUR ENGINES of the pass, by the leg that uses them (plan A3, A7; owner ruling R-145-16 holds their builds):
  ``embed``    the text embedder        shortlist leg
  ``propose``  the generation engine    proposal leg
  ``decide``   d3                       d3 leg (its identity is the d3 pin, read by the bracket of its own plane)
  ``judge``    the adjudication engine  pack leg (its weights root must be the certified one: :attr:`Planes.door`)
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from d3trials.contract import Plane as DecidePlane

ENGINES = ("embed", "propose", "decide", "judge")
Messages = list[dict[str, str]]


class Width(Protocol):
    """The width a leg may run at and where the number came from (the shared resolver's reading)."""

    @property
    def k(self) -> int: ...
    @property
    def source(self) -> str: ...


@dataclass(frozen=True)
class Door:
    """The pack leg's door: does the adjudication engine report the certified weights root (INV.03b's question)?"""

    ok: bool
    shown: str


@dataclass(frozen=True)
class Planes:
    """Everything the legs need, injected.

    ``embed(texts)``: one vector per text, the request's cache busted. ``propose(messages, max_tokens)`` and
    ``judge(messages, max_tokens)``: one chat completion's text, thinking stated OFF, temperature 0, cache busted.
    ``identity(engine)``: the serve identity of ``embed`` / ``propose`` / ``judge`` as compared fields, or None when
    it cannot be read. ``cap(engine)``: the running dispatcher's cap for that engine. ``door()``: see :class:`Door`.
    ``is_unavailable(exc)``: True when the plane did not answer at all (an outage or a timeout: the leg pauses,
    the row is not charged); any other exception of a call is that row's own error.
    """

    embed: Callable[[list[str]], list[list[float]]]
    propose: Callable[[Messages, int], str]
    judge: Callable[[Messages, int], str]
    decide: DecidePlane
    identity: Callable[[str], dict[str, Any] | None]
    cap: Callable[[str], Width]
    door: Callable[[], Door]
    is_unavailable: Callable[[BaseException], bool]
    alias: Callable[[str], str]
