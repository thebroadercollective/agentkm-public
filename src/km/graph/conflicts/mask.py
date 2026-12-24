"""C-5 OF DESIGN-CONTRADICT-RETURN r1.2, THE SHOW MASK (owner R-147-283 D1; R-147-287 O-1, O-2): what a lit gate's reading
covers, by KIND OF VALUE and the TWO FACTS' OWN LANGUAGES, never by the entity's cell alone.

THE KEY of a pair: ``<kind>:<l1>-<l2>``, the kind of its values (number, date, code, yes_no; any other value type by its
own name) and its two facts' languages, sorted (``en-en``; ``en-ru`` is ``ru-en`` too). A gate row names the keys its
reading covered in its evidence (``mask_keys``); a key it does not name was NOT READ. 'mixed', 'und', p_latin, ar,
other and every pair of two languages are unread until a reading names them.

THE MASK ONLY WITHHOLDS, inside a lit gate (the three gates per cell and the INV.03 text are unchanged):
* a GENUINE pair whose key the cell's ':show' gate did not read is HELD (:data:`HELD_MASK`), never shown;
* inside a lit ':act' cell, a MODEL set-aside of a pair whose key the ':act' gate did not read is HELD, not set aside
  (N6: no reading covers the verifier there); a class typed by CODE stands.
A gate lit later with the key reaches the held pairs (``recheck.shown_or_held``).

DESIGN CLARIFICATION (lane s147-contra): the design names the ':show' row's evidence; ':act''s own criterion per cell
(section 6) needs its own read keys, so EACH gate row carries its own ``mask_keys`` and a gate without the list has read
no key. This file decides what the machine does with a pair: it is in the plane's identity (``plane._DECIDING``)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final

__all__ = [
    "EVIDENCE_KEY",
    "HELD_MASK",
    "KINDS",
    "key",
    "read",
    "same_language_keys",
]

#: the gate row's evidence key that names the mask keys its reading covered
EVIDENCE_KEY: Final = "mask_keys"
#: why a pair is HELD by the mask (conflict_acts.evidence.held_reason; km.graph.conflicts.classes names it too)
HELD_MASK: Final = "mask_key_unread"
#: value type -> the kind the test reads it as (DESIGN-CONTRADICT-RETURN 6: the four kinds compared at the return)
KINDS: Final[Mapping[str, str]] = {
    "quantity": "number",
    "date": "date",
    "identifier": "code",
    "boolean": "yes_no",
}


def _lang(language: str | None) -> str:
    got = (language or "").strip().lower()
    return got or "und"


def key(value_type: str, language_a: str | None, language_b: str | None) -> str:
    """The pair's mask key."""
    a, b = sorted((_lang(language_a), _lang(language_b)))
    return f"{KINDS.get(value_type, value_type)}:{a}-{b}"


def read(evidence: Mapping[str, Any] | None) -> frozenset[str]:
    """The keys a gate row's reading covered (its evidence's ``mask_keys``); none = nothing read."""
    got = (evidence or {}).get(EVIDENCE_KEY)
    if not isinstance(got, list | tuple):
        return frozenset()
    return frozenset(k for k in got if isinstance(k, str) and ":" in k)


def same_language_keys(
    languages: Iterable[str], kinds: Iterable[str] = KINDS.values()
) -> list[str]:
    """Every ``<kind>:<l>-<l>`` key of ``languages`` (a reading's own list is the owner packet's; this builds one)."""
    return sorted(f"{k}:{lang}-{lang}" for k in kinds for lang in {_lang(x) for x in languages})
