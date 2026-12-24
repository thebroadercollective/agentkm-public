"""PDF letters the font does not name (OI-1284): how much of a page they are.

A font's ToUnicode map can give a glyph no character, or U+FFFD. MuPDF's default read then puts the GLYPH NUMBER in the
text as if it were a code point (``TEXT_CID_FOR_UNKNOWN_UNICODE``), so a wrong letter of any script stands there and every
text check passes. The same read without that fallback gives U+FFFD exactly at those glyphs: that is what is counted here.
What the text looks like is never asked.

**Three independent reasons to send the page to OCR.**

1. *Letters lost in a font that reads.* A glyph that draws ink, of a font that also draws named letters or digits on the
   page, stands for a letter: :data:`UNREADABLE_SHARE` of the page's visible characters.
2. *Most of the page has no name.* Half or more of the visible characters are unnamed, whatever fonts draw them.

3. *One sign lost in a word, a number or a unit* (D-3012, D-3042; :func:`_contact`), at any share. Unknown ink beside a
   letter, digit, mark or unit sign, even in another font, an operator against its operand too. And, of a font that names
   letters on the page: the last digit after a decimal point, an initial before its full stop, and ink that stands alone
   after a word of its line and has a letter's height (a whole number, a one-letter word, a spaced comparison).

NEVER a loss: a blank, whatever line or frame runs through its place; glyph 0, the box for a character the font does not
have, which OCR cannot read either; a small bullet of a font of signs, tight against the word that begins a line.

**Not caught:** a map that names a WRONG character; a whole number that BEGINS a line (a bullet of the same font looks the
same), or stands alone in a font that names no letter; a lone sign lower than a letter (the Persian zero, a minus), or in
a turned line. They are recorded where the font names letters. A page whose glyph numbers happen to be the right letters
is read by OCR too, and so is one with a lost separator as tall as a letter. Counts only leave this module, never text.
"""

from __future__ import annotations

import itertools
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

from km.common.lang import Script, script_of

if TYPE_CHECKING:
    import fitz

    from km.common.mupdf import PageGlyph

#: Rule 1: 2.5 percent is about one word in ten. It rests on the distribution alone (605 PDFs, 81,932 pages, 1,571 with
#: such a letter, 2026-12-16): sound pages end at 0.023 (a hyphen the font does not name), pages of the damaged fonts lie at
#: 0.025-0.10 and 0.12-0.91, 9 pages between 0.02 and the bar. To be looked at again on the larger ingest's smoke run.
UNREADABLE_SHARE = 0.025


@dataclass(frozen=True)
class UnnamedLetters:
    """Of ``visible`` characters on the page: ``unnamed`` glyphs without a name, ``letters`` of them by rule 1."""

    letters: int
    unnamed: int
    visible: int
    touching: int = 0

    @property
    def share(self) -> float:
        return self.letters / self.visible

    @property
    def unnamed_share(self) -> float:
        return self.unnamed / self.visible

    @property
    def dense(self) -> bool:
        return self.share >= UNREADABLE_SHARE or 2 * self.unnamed >= self.visible

    @property
    def unreadable(self) -> bool:
        return self.touching > 0 or self.dense

    def counts(self) -> dict[str, float]:
        return {
            "unnamed_letters": self.letters,
            "unnamed_glyphs": self.unnamed,
            "touching": self.touching,
            "characters": self.visible,
            "share": round(self.share, 4),
            "unnamed_share": round(self.unnamed_share, 4),
        }


def _joins(char: str | None) -> bool:
    """Part of a word, a number or a unit."""
    return bool(char) and (
        any(c.isalnum() or unicodedata.category(c).startswith("M") for c in char)
        or char in "%‰‱°℃℉٪ℓ′″"
    )


def _contact(line: Sequence[PageGlyph], i: int, shortest: Mapping[str, float]) -> bool:
    """Rule 3 for the unnamed glyph ``i`` of its line. ``shortest``: font -> the height of the lowest letter or digit it
    names on the page (type sizes); no entry = it names none."""
    glyph = line[i]
    if glyph.missing:
        return False
    left = line[i - 1].char if i else ""
    right = line[i + 1].char if i + 1 < len(line) else ""
    after_a_word = any(_joins(g.char) for g in line[:i])
    low, high = glyph.reach or (0.0, 1.0)
    names_letters = glyph.font in shortest
    if _joins(left) or _joins(right):
        # a small bullet: a font of signs, before the first word of the line, a third of the type high (a plus or a
        # comparison is taller) and not raised (a degree or a minute sign is)
        bullet = not names_letters and not after_a_word and (right or "").isalpha()
        return not (bullet and high - low < 0.35 and high < 0.6)
    if not names_letters:
        return False
    if right == "." or (left and left in ".,٫٬" and i > 1 and (line[i - 2].char or "").isdigit()):
        return True
    stands = glyph.reach is not None and low <= 0.05 and high >= shortest[glyph.font] - 0.05
    return after_a_word and stands


def unnamed_letters(page: fitz.Page) -> UnnamedLetters | None:
    """The page's reading; ``None`` when no contact is seen, no letter is unnamed and the other unnamed glyphs are under
    :data:`UNREADABLE_SHARE` (nearly every page: it costs one plain text read)."""
    from km.common.mupdf import page_text_unmapped, page_unmapped_lines

    if "\ufffd" not in page_text_unmapped(page):
        return None
    lines = list(page_unmapped_lines(page))
    shortest: dict[str, float] = {}
    for g in itertools.chain.from_iterable(lines):
        if g.char is not None and g.char.isalnum():
            height = g.reach[1] if g.reach else 1.0
            shortest[g.font] = min(height, shortest.get(g.font, height))
    unnamed = [(line, i) for line in lines for i, g in enumerate(line) if g.char is None]
    visible = sum(g.char is None or not g.char.isspace() for line in lines for g in line)
    letters = sum(line[i].font in shortest for line, i in unnamed)
    touching = sum(_contact(line, i, shortest) for line, i in unnamed)
    if not touching and not letters and len(unnamed) < UNREADABLE_SHARE * max(visible, 1):
        return None
    return UnnamedLetters(letters, len(unnamed), visible, touching)


# --- other formats: a count, no act ---------------------------------------------------------------

#: First word of the Unicode names of letters that stand beside known letters in ordinary text.
_NATURAL = frozenset(
    "LATIN GREEK CYRILLIC ARABIC MODIFIER CJK IDEOGRAPHIC HIRAGANA KATAKANA KATAKANA-HIRAGANA HALFWIDTH HANGUL"
    " BOPOMOFO VERTICAL THAI LAO KHMER MYANMAR TIBETAN".split()
)


@lru_cache(maxsize=1 << 14)
def _foreign(ch: str) -> bool:
    plain = unicodedata.normalize("NFKC", ch)[:1]
    if unicodedata.category(ch) == "Cn":
        return True
    return (
        plain.isalpha()
        and script_of(plain) is Script.OTHER
        and unicodedata.name(plain, "?").split()[0] not in _NATURAL
    )


def foreign_letters(text: str) -> int:
    """Letters of scripts no known language uses that touch a letter of a known one. A hint for an admin, never a
    verdict: a formula or a mixed index has some too."""
    if text.isascii():
        return 0
    odd = [ch > "ɏ" and _foreign(ch) for ch in text]

    def known(i: int) -> bool:
        return 0 <= i < len(text) and not odd[i] and text[i].isalpha()

    return sum(bad and (known(i - 1) or known(i + 1)) for i, bad in enumerate(odd))
