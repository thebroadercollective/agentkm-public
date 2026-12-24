"""THE ONE SEAM to the plane's C-5 mask function (CARD 2: "computed by the plane's own mask function, imported, not
copied"). ``km.graph.conflicts.mask.key`` lands with P1a (lane s147-contra); on a tree without it every caller REFUSES by
name, never falls back to a copy. Tests inject a stand-in through :func:`use`. The SLOT box (the sampling stratum) is the
kit's own string in the same shape (``<kind>:<l1>-<l2>``, languages sorted) and is never the reading box."""

from __future__ import annotations

from collections.abc import Callable

from .const import Refused

_override: Callable[[str, str | None, str | None], str] | None = None


def use(fn: Callable[[str, str | None, str | None], str] | None) -> None:
    """Tests only: put a stand-in for the plane's key function (None restores the import)."""
    global _override
    _override = fn


def mask_key(value_type: str, language_a: str | None, language_b: str | None) -> str:
    """The pair's READING box: the plane's own C-5 key of the two facts as stored."""
    if _override is not None:
        return _override(value_type, language_a, language_b)
    try:
        from km.graph.conflicts import mask  # P1a (lane s147-contra)
    except ImportError as exc:  # pragma: no cover - depends on the tree
        raise Refused(
            "km.graph.conflicts.mask is not on this tree: the reading box needs P1a's C-5 function (owed), never a copy"
        ) from exc
    return mask.key(value_type, language_a, language_b)


def slot_box(kind: str, lang_a: str, lang_b: str) -> str:
    """The SAMPLING box of a slot: ``<kind>:<l1>-<l2>`` with the languages sorted (the mask key's shape)."""
    a, b = sorted((lang_a, lang_b))
    return f"{kind}:{a}-{b}"
