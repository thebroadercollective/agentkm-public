"""THE KEY OF A PROPERTY WORDING (DESIGN-KG 1.7): (language, normalised surface, value type), the claim's OWN wording and
never its attribute row.

THE NORMALISER is the labelled check's, byte for byte in effect (CARD-PROPLABEL r1.2 4.1, its kit's ``norm_key``): NFKC,
casefold, every whitespace or separator codepoint one space (U+0085 and the no-break spaces among them: the C1 whitespace
audit), runs collapsed. Punctuation is kept, and so is U+200C, the zero-width non-joiner of Farsi.

WHY NOT THE CONFLICT PLANE'S WORDS (km.graph.conflicts.population:qualifier_key, lane L5), which fold punctuation too: the
check confirms wordings at THIS grain. On a coarser key one confirmed wording would hide every wording that differs from it
by a dot or a plus sign, and nobody read those. The two agree in the one direction that matters: two wordings with one key
here have one key there (pinned by test), so that a fact's category never splits what that plane joins."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import NamedTuple

from km.graph.contract.rows import fits_index

__all__ = ["WordingKey", "fits", "key_of", "key_sha", "normal_wording"]

_SPACES = re.compile(" +")


class WordingKey(NamedTuple):
    language: str
    norm_surface: str
    value_type: str


def normal_wording(surface: str) -> str:
    x = unicodedata.normalize("NFKC", surface).casefold()
    x = "".join(
        " " if (ch.isspace() or unicodedata.category(ch) in ("Zs", "Zl", "Zp")) else ch for ch in x
    )
    return _SPACES.sub(" ", x).strip()


def key_of(language: str, surface: str, value_type: str) -> WordingKey:
    return WordingKey(language, normal_wording(surface), value_type)


def fits(key: WordingKey) -> bool:
    """May this key stand in the table? False for an empty wording and for one over the contract's keyed-text bound
    (CONTRACT-K3 3.2): such a fact is not mapped, is counted, and stays visible."""
    return bool(key.norm_surface) and fits_index(key.norm_surface)


def key_sha(key: WordingKey) -> str:
    """The key without its text: what an audit row may hold (LANE.09)."""
    return hashlib.sha256("\x1f".join(key).encode("utf-8")).hexdigest()
