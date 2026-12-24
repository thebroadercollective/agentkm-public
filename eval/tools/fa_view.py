"""TC-FA-6 view rule ``fa-view-1`` (lane fa-cards, session 142): the orthographic VIEWS a Persian pair is matched under.

Why it exists (probe p01): the shipped S-leg matcher ``km.claims.fact_match`` normalises with NFKC + whitespace
collapse + casefold and locates quotes byte-exact or whitespace-collapsed. None of that folds Arabic yeh / kaf onto the
Persian letters, ZWNJ onto a space or onto nothing, Persian digits onto ASCII, or harakat / tatweel away. Two renderings of
ONE Persian fact that differ only in those ways therefore read UNDECIDED or NO_MATCH, a class English cannot have, so
the parity reading against the English control would measure spelling, not extraction.

The view is a VIEW ONLY (Farsi DESIGN section 2.2: the fold never touches a stored character). Three views, each applied
to the chunk text and to every field of both sides, then the shipped matcher runs unchanged on the result:

* ``identity`` : the strings as written (so a shipped MATCH is never lost);
* ``split``    : ``km.common.fa_fold`` F0 + ``DELTA_FTS_SPLIT`` (ZWNJ -> U+0020, digits -> ASCII);
* ``solid``    : F0 + ``DELTA_FTS_SOLID`` (ZWNJ deleted, digits -> ASCII);

and in ``split`` / ``solid`` the Arabic decimal separator U+066B -> "." and the Arabic thousands separator
U+066C -> "," (``fact_match.numbers`` reads neither). F0 = yeh / kaf substitution, presentation forms expanded,
tatweel + every Arabic Mn mark + bidi marks and controls + the quote-only zero-width characters deleted.

A pair's verdict over the views (``tc_fa_6_score.view_pair``): MATCH when any view reads MATCH; otherwise NO_MATCH
when a folded view reads NO_MATCH; otherwise UNDECIDED. No view deletes whitespace: the ``DELTA_LOCATE`` whitespace
drop would change how numbers and determiners tokenise on the ENGLISH control as well.
"""

from __future__ import annotations

from functools import lru_cache

from km.common import fa_fold

VIEW_ID = "fa-view-1"
VIEWS: tuple[str, ...] = ("identity", "split", "solid")

#: U+066B ARABIC DECIMAL SEPARATOR, U+066C ARABIC THOUSANDS SEPARATOR -> the forms ``fact_match.numbers`` parses.
NUMERIC_PUNCT: dict[str, str] = {"٫": ".", "٬": ","}

_DELTAS = {"split": fa_fold.DELTA_FTS_SPLIT, "solid": fa_fold.DELTA_FTS_SOLID}


def view_text(s: str, name: str) -> str:
    """``s`` under the named view. ``identity`` returns ``s`` itself."""
    if name == "identity":
        return s
    if name not in _DELTAS:
        raise ValueError(f"unknown view {name!r}; expected one of {VIEWS}")
    return _folded(s, name)


@lru_cache(maxsize=200_000)
def _folded(s: str, name: str) -> str:
    """Memoised: a chunk text is paired with every claim on it, and the fold is a pure function of the string."""
    folded, _ = fa_fold.fold_view(s, _DELTAS[name])
    return "".join(NUMERIC_PUNCT.get(ch, ch) for ch in folded)


def merge_key_text(s: str) -> str:
    """The text a lane-merge key is built from: the ``solid`` view (one key per orthographic class)."""
    return view_text(s, "solid")
