"""WHAT TWO WRITTEN NAMES HAVE IN COMMON (lane L3b; DESIGN-KG r1.6 1.5.3): the pure name functions of the generators.
Every answer is a reason to PROPOSE a pair, never to join one (INV.04). No I/O, no model; where a language has no list
(km.graph.link.data) the rule that needs it does not fire (K-R13)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Final

from km.claims.fa_key import fa_key, has_arabic_letter
from km.common.lang import Script, dominant_script, script_of
from km.graph.contract.name_key import name_key
from km.graph.link import data

__all__ = [
    "LooseView",
    "PersonName",
    "VersionReference",
    "acronym_letters",
    "acronyms_of",
    "designators",
    "family_stem",
    "fold",
    "is_short_form_of",
    "loose_match",
    "loose_view",
    "name_script",
    "person_match",
    "person_name",
    "scripts_of",
    "subset_match",
    "tokens",
    "version_reference",
]

# --------------------------------------------------------------------------------------------------- folding and tokens

_LATIN_LETTERS: Final = str.maketrans(
    {"ł": "l", "ø": "o", "đ": "d", "ð": "d", "þ": "th", "æ": "ae", "œ": "oe", "ı": "i", "ё": "е"}
)
#: Letters, digits, and the two signs that are part of a name where they follow a letter (C#, C++).
_TOKEN: Final = re.compile(r"[^\W_]+[#+]*", re.UNICODE)


@lru_cache(maxsize=65536)
def fold(surface: str) -> str:
    """The name key with DIACRITICS folded: the marks of Latin letters, Russian 'ё', and for a name in Arabic script the
    stored Farsi key's folds (km.claims.fa_key). Other scripts keep theirs (a Cyrillic 'й' is no marked 'и')."""
    s = name_key(surface)
    if has_arabic_letter(s):
        s = " ".join(fa_key(s).split())
    out: list[str] = []
    for ch in s.translate(_LATIN_LETTERS):
        if script_of(ch) is Script.LATIN:
            out.extend(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
        else:
            out.append(ch)
    return "".join(out)


def tokens(surface: str) -> tuple[str, ...]:
    """The folded name's words, inner punctuation removed."""
    return tuple(_TOKEN.findall(fold(surface)))


def scripts_of(surfaces: Iterable[str]) -> frozenset[Script]:
    """The scripts a thing is WRITTEN in: the dominant one of each name that has a letter of a known script."""
    found = (dominant_script(s) for s in surfaces)
    return frozenset(s for s, share in found if share > 0 and s is not Script.OTHER)


def name_script(surface: str) -> Script:
    return dominant_script(surface)[0]


# ------------------------------------------------------------------------------------------------------------- G-LOOSE


@dataclass(frozen=True)
class LooseView:
    """A name without diacritics and inner punctuation (``full``), and what is left of it when ONE leading or trailing
    type word is dropped: (the rest, the dropped word's class)."""

    full: str
    dropped: tuple[tuple[str, str], ...] = ()


def _long_enough(s: str) -> bool:
    return sum(ch.isalnum() for ch in s) >= 2


@lru_cache(maxsize=64)
def _type_words(language: str) -> tuple[tuple[tuple[str, ...], str, bool], ...]:
    """(the word's tokens, its class, may it stand in front) for one language; the longest first."""
    out: list[tuple[tuple[str, ...], str, bool]] = []
    for cls, words in data.TYPE_WORDS.get(language, {}).items():
        out += [(tokens(w), cls, True) for w in words]
    if language in data.LIST_LANGUAGES:
        for form, cls in data.LEGAL_FORMS.items():
            out.append((tokens(form), cls, name_script(form) is Script.CYRILLIC))
    return tuple(sorted({o for o in out if o[0]}, key=lambda o: (-len("".join(o[0])), o)))


@lru_cache(maxsize=65536)
def loose_view(surface: str, language: str) -> LooseView:
    toks = tokens(surface)
    full = "".join(toks)
    found: dict[str, str] = {}

    def keep(rest: str, cls: str) -> None:
        if _long_enough(rest) and rest != full:
            found.setdefault(rest, cls)

    connectors = {t for w in data.CONNECTORS.get(language, ()) for t in tokens(w)}
    for word, cls, in_front in _type_words(language):
        n = len(word)
        if name_script("".join(word)) is Script.HAN:
            w = "".join(word)  # Han is written without spaces: the word is a suffix of the last one
            if len(toks) and toks[-1].endswith(w):
                keep(full[: -len(w)], cls)
            continue
        if len(toks) <= n:
            continue
        if in_front and toks[:n] == word:
            rest = toks[n:]
            if rest[0] in connectors and len(rest) > 1:
                rest = rest[1:]
            keep("".join(rest), cls)
        if toks[-n:] == word:
            keep("".join(toks[:-n]), cls)
    return LooseView(full, tuple(sorted(found.items())))


def loose_match(a: LooseView, b: LooseView) -> float | None:
    """1.0: one spelling but for marks and punctuation; 0.9: one of them carries a type word the other does not; 0.8: each
    carries a way of writing the SAME type word (Ltd / Limited). Two DIFFERENT type words are never dropped together: the
    X province and the X city, X Ltd and X Inc are two things more often than one."""
    if not a.full or not b.full:
        return None
    if a.full == b.full:
        return 1.0 if _long_enough(a.full) else None
    if any(rest == b.full for rest, _c in a.dropped) or any(
        rest == a.full for rest, _c in b.dropped
    ):
        return 0.9
    return 0.8 if set(a.dropped) & set(b.dropped) else None


# -------------------------------------------------------------------------------------------------------------- G-ACRO

_ACRONYM = re.compile(r"[^\W_]{2,10}", re.UNICODE)


def acronym_letters(surface: str) -> str | None:
    """The folded letters of a SHORT FORM: one word of 2 .. 10 letters and digits, starting with a letter, most of its
    letters capital (dots between them allowed: U.N.O.). ``None`` for anything else, so for every uncased script."""
    s = surface.strip()
    if re.fullmatch(r"(?:[^\W\d_]\.){2,10}", s):
        s = s.replace(".", "")
    if not _ACRONYM.fullmatch(s) or not s[0].isalpha():
        return None
    letters = [ch for ch in s if ch.isalpha()]
    upper = sum(ch.isupper() for ch in letters)
    return fold(s) if len(letters) >= 2 and upper >= 2 and upper * 10 >= len(letters) * 6 else None


@lru_cache(maxsize=65536)
def acronyms_of(surface: str, language: str) -> frozenset[str]:
    """The initials a name of two or more words may be shortened to: of every word, and of the words its language does not
    leave out (no list: every word)."""
    words = tokens(surface)
    if len(words) < 2 or name_script(surface) in (Script.HAN, Script.OTHER):
        return frozenset()
    skip = {t for w in data.ACRONYM_SKIP.get(language, ()) for t in tokens(w)}
    content = [w for w in words if w not in skip]
    out = {"".join(w[0] for w in words)}
    if len(content) >= 2:
        out.add("".join(w[0] for w in content))
    return frozenset(a for a in out if len(a) >= 2)


def is_short_form_of(short: str, long: str, language: str, *, cued: bool) -> bool:
    """Where one chunk puts ``short`` beside ``long`` as its short form: an acronym-shaped word beside a name of two or
    more words; or, where the text says so in words (``cued``), any shorter name."""
    if len(fold(short)) >= len(fold(long)):
        return False
    if cued:
        return True
    return acronym_letters(short) is not None and len(tokens(long)) >= 2


# ------------------------------------------------------------------------------------------------------------ G-SUBSET

_YEAR = re.compile(r"1[89]\d{2}|20\d{2}|1[34]\d{2}")


@lru_cache(maxsize=65536)
def designators(surface: str) -> frozenset[str]:
    """The DISTINGUISHING designator tokens of a name: a word with a digit in it that is more than a small ordinal or a
    year (NK880, 747; not 2, not 1997). A hyphen inside one does not split it (NK-880 = NK880)."""
    joined = re.sub(r"(?<=[^\W\d_])-(?=\d)|(?<=\d)-(?=[^\W\d_])", "", fold(surface))
    out: set[str] = set()
    for t in _TOKEN.findall(joined):
        digits = sum(ch.isdigit() for ch in t)
        if digits and not _YEAR.fullmatch(t) and (digits >= 3 or digits < len(t)):
            out.add(t)
    return frozenset(out)


def subset_match(a: str, b: str) -> bool:
    """The two carry the SAME distinguishing designators and the words of one are all words of the other (a designation
    with and without its type word or maker's name)."""
    da = designators(a)
    if not da or da != designators(b):
        return False
    ta, tb = set(tokens(a)), set(tokens(b))
    return ta != tb and (ta < tb or tb < ta)


# ------------------------------------------------------------------------------------------------------------ G-PERSON


@dataclass(frozen=True)
class PersonName:
    """A personal name's written parts: whole words and initials, titles dropped, order not kept."""

    words: frozenset[str]
    initials: tuple[str, ...]


@lru_cache(maxsize=65536)
def person_name(surface: str, language: str) -> PersonName:
    titles = {t for w in data.TYPE_WORDS.get(language, {}).get("title", ()) for t in tokens(w)}
    parts = [t for t in tokens(surface) if t not in titles]
    if name_script(surface) is Script.HAN:
        s = "".join(parts)
        for w in data.TYPE_WORDS.get(language, {}).get("title", ()):
            s = s.removesuffix(w)
        return PersonName(frozenset({s} if len(s) >= 2 else ()), ())
    return PersonName(
        frozenset(p for p in parts if len(p) >= 2), tuple(sorted(p for p in parts if len(p) == 1))
    )


def _fits(initials: Iterable[str], words: Iterable[str], others: Iterable[str]) -> bool:
    """Every initial stands for a word of the other name not used yet, or for one of its initials; a name with neither
    left says nothing against it."""
    free = [w[0] for w in words] + list(others)
    if not free:
        return True
    for i in initials:
        if i not in free:
            return False
        free.remove(i)
    return True


def person_match(a: PersonName, b: PersonName) -> bool:
    """The shorter name is a form of the longer one: its words are among the other's, one at least of three letters (two
    in Han), and no initial contradicts a word or an initial of the other (surname alone; initials for given names; another
    order)."""
    for x, y in ((a, b), (b, a)):
        if x.words <= y.words and any(
            len(w) >= 3 or script_of(w[0]) is Script.HAN for w in x.words
        ):
            if _fits(x.initials, y.words - x.words, y.initials) and (
                x.words != y.words or _fits(y.initials, (), x.initials)
            ):
                return True
    return False


# ----------------------------------------------------------------------------------------------------------- G-VERSION


@dataclass(frozen=True)
class VersionReference:
    """A name of the form [a parent's name] + [a version word] + [an ordinal]: the parent's folded words."""

    parent: tuple[str, ...]


_ORDINAL = re.compile(r"\d+(?:\.\d+)*[a-z]?|\d+(?:st|nd|rd|th)|[ivx]{1,5}|[a-z]", re.UNICODE)
_GLUED = re.compile(r"v(?:er)?\d+(?:\.\d+)*[a-z]?")
_HAN_VERSION = re.compile(r"(.+?)第?[\d.〇零一二三四五六七八九十]+(?:版本|修订版|版|代)")
_DOTTED = re.compile(r"[^\W_]+(?:\.\d+)+|[^\W_]+", re.UNICODE)


@lru_cache(maxsize=65536)
def version_reference(surface: str, language: str) -> VersionReference | None:
    words = {t for w in data.VERSION_WORDS.get(language, ()) for t in tokens(w)}
    if not words:
        return None
    if language == "zh":
        m = _HAN_VERSION.fullmatch(fold(surface).replace(" ", ""))
        return VersionReference(tokens(m.group(1))) if m and len(m.group(1)) >= 2 else None
    spelled = {t for w in data.ORDINAL_WORDS.get(language, ()) for t in tokens(w)}
    toks = tuple(_DOTTED.findall(fold(surface)))

    def ordinal(t: str) -> bool:
        return _ORDINAL.fullmatch(t) is not None or t in spelled

    parent: tuple[str, ...] = ()
    if len(toks) >= 2 and language == "en" and _GLUED.fullmatch(toks[-1]):
        parent = toks[:-1]
    elif len(toks) >= 3:
        if toks[-2] in words and ordinal(toks[-1]) or ordinal(toks[-2]) and toks[-1] in words:
            parent = toks[:-2]
        elif ordinal(toks[0]) and toks[1] in words:
            rest = toks[2:]
            linked = {t for w in data.CONNECTORS.get(language, ()) for t in tokens(w)}
            parent = rest[1:] if rest[0] in linked else rest
    return VersionReference(parent) if parent and _long_enough("".join(parent)) else None


# ------------------------------------------------------------------------------------------------------------ G-FAMILY

_NAME_PARTS = re.compile(r"[^\W_]+", re.UNICODE)


def family_stem(filename: str) -> tuple[tuple[str, ...], str | None]:
    """A file's name without its extension and without ONE language mark at its end or start: (the parts left, the
    marked language). 'annual_report-en.pdf' and 'annual report (RU).docx' have one stem and two languages."""
    base = filename.rsplit("/", 1)[-1]
    stem, dot, ext = base.rpartition(".")
    if not dot or not ext.isalnum() or len(ext) > 5:
        stem = base
    parts = tuple(p.casefold() for p in _NAME_PARTS.findall(stem))
    marks: Mapping[str, str] = data.FILE_LANGUAGE_MARKS
    if len(parts) >= 2 and parts[-1] in marks:
        return parts[:-1], marks[parts[-1]]
    if len(parts) >= 2 and parts[0] in marks:
        return parts[1:], marks[parts[0]]
    return parts, None
