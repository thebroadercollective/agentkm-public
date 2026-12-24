"""UNRESOLVED REFERENCES (DESIGN-KG 1.7 CQ-3, BR-OQ13-a; R-147-18 (4)): a fact whose VALUE opens with a word that points at
something the value does not name ("these ..."). Code, per language, over closed lists of function words (invented here,
read off no document).

IT FIRES ONLY WHEN ALL OF THIS HOLDS: the claim's language has a list; its value is text; the value OPENS with a listed
pointing word; and nothing after it could be what the word points at. What counts as such an antecedent is read widely, so
that a doubt leaves the fact visible: a digit, a quotation, a colon or a bracket, a word in another script than the
language's, and, where the script has capitals, a capitalised word.

LEFT OUT ON PURPOSE, because each is as often something else: English "that" and "such as", Russian "это" (the copula) and
"данные" (data), Chinese "此" (inside "besides") and "这样", Farsi "آن" alone.

Its precision and recall are read per language on a drawn sample before [graph.hide].unresolved_reference goes on (1.7);
this module makes no claim about either."""

from __future__ import annotations

import re
import unicodedata

__all__ = ["DETECTOR_VERSION", "LANGUAGES", "is_unresolved"]

#: goes on the record of every run that used the detector; raised by any change of a list or of the rule
DETECTOR_VERSION = 1

_WORDS: dict[str, tuple[str, ...]] = {
    "en": (
        "this",
        "these",
        "those",
        "such",
        "the above",
        "the above-mentioned",
        "the aforementioned",
        "the former",
        "the latter",
    ),
    "ru": (
        "этот",
        "эта",
        "эти",
        "эту",
        "этого",
        "этой",
        "этому",
        "этим",
        "этих",
        "этими",
        "вышеуказанный",
        "вышеуказанная",
        "вышеуказанное",
        "вышеуказанные",
        "вышеуказанных",
        "вышеупомянутый",
        "вышеупомянутая",
        "вышеупомянутое",
        "вышеупомянутые",
        "вышеупомянутых",
    ),
    # NEEDS NATIVE CHECK (fa): matching words, never shown
    "fa": ("این", "اینها", "این‌ها", "آنها", "آن‌ها", "چنین"),
}
#: written without spaces: the opening characters, longest first
_HAN = (
    "这些",
    "这个",
    "这种",
    "这类",
    "那些",
    "那个",
    "那种",
    "此类",
    "此种",
    "上述",
    "前述",
    "该",
)
LANGUAGES: tuple[str, ...] = ("en", "fa", "ru", "zh")

_NOT_A_POINTER = re.compile(r"such\s+as\b")
_OPENING = re.compile(r"^[\s\"'“”«»„‘’(\[–—-]+")
_NAMES_SOMETHING = re.compile(r"[\d\"“”«»„‘’:：()\[\]（）《》「」]")
_LATIN = re.compile(r"[A-Za-z]")
_CAPITALISED = re.compile(r"(?<!\w)[A-ZА-ЯЁ]")


def _rest(text: str, language: str) -> str | None:
    """What follows the pointing word the value opens with, or None when it opens with none."""
    if language == "zh":
        for w in _HAN:
            if text.startswith(w):
                return text[len(w) :]
        return None
    low = text.casefold()
    if language == "en" and _NOT_A_POINTER.match(low):
        return None
    for w in sorted(_WORDS[language], key=len, reverse=True):
        if low.startswith(w) and not low[len(w) : len(w) + 1].isalnum():
            return text[len(w) :]
    return None


def is_unresolved(language: str, value_type: str, value: str | None) -> bool:
    if language not in LANGUAGES or value_type != "text" or not value:
        return False
    text = _OPENING.sub("", unicodedata.normalize("NFC", value))
    rest = _rest(text, language)
    if rest is None or _NAMES_SOMETHING.search(rest):
        return False
    if language in ("en", "ru"):
        if _CAPITALISED.search(rest):
            return False
        return not (language == "ru" and _LATIN.search(rest))
    return not _LATIN.search(rest)
