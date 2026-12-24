#!/usr/bin/env python3
"""Right-to-left transcript check (session 142, plan lane C7 / item FA-23; owner ruling R-142-40).

A scan-simulation page is gold only if its transcript reads in LOGICAL order: the order in which the text is
spoken and stored, first letter first. A PDF text extractor can emit a right-to-left line in VISUAL order instead
(the letters as they sit on the paper, left to right), and a transcript like that looks plausible to anyone who
cannot read the script while every word in it is backwards. This tool takes a transcript and the text it was made
from, and refuses a transcript whose reading order is reversed.

What it reads as evidence, line by line of the transcript:

- **Letters inside a word.** A right-to-left word of three or more letters that is NOT a word of the source,
  while the same word read backwards IS one, is a reversed word. A word found as it stands is a forward word. A
  word whose reverse is also a source word counts for neither side.
- **Words in sequence.** Two neighbouring tokens of the transcript line (right-to-left words, Latin words and
  numbers alike) that stand side by side in the source in that order are forward; in the opposite order, reversed.
  This is what makes a line that mixes Persian with Latin words or digits judged in its logical order: the Latin
  word and the number are expected exactly where the sentence reads them, and they are never read backwards.
- **Marks that need no source.** (a) A built-in list of very common Persian and Arabic words (`LEXICON`), read
  forwards and backwards. (b) Letters and letter forms with a fixed place in a word: alef madda opens a word and
  never closes one, teh marbuta and heh-with-yeh close one, and an Arabic presentation form says outright whether
  it is an initial or a final form. These also catch the trap of a source that is itself reversed.

Two kinds of source (``source_kind``):

- ``independent`` (the default): text that is in logical order by construction and was not extracted from the
  rendering -- the text of an HTML or plain-text original. A source line may vouch for the same transcript line.
- ``same-extraction``: the document's own extracted text, the only reference a PDF original has. A line that the
  file stores in visual order (measured on the staged Farsi PDFs: a journal's running header) is reversed in every
  extraction of that file and would vouch for itself. In this mode the evidence of source lines identical to the
  transcript line is discarded: a line is judged by whether its words recur ELSEWHERE in the document, forwards
  or backwards, and the document as a whole must read forward by the built-in marks.

The verdicts:

- ``pass-ltr``           the transcript holds no right-to-left word; it is passed through unchanged, unjudged.
- ``pass``               no line is reversed, and the transcript is tied to its source (or, with no source, the
                         built-in marks alone read forward).
- ``refused-reversed``   at least one line reads reversed, or the built-in marks read reversed over the page.
- ``refused-unverified`` right-to-left text that the evidence cannot certify: too little of it is found in the
                         source, the source itself reads reversed, or there are too few built-in marks to tell.

A pass says that no line was FOUND reversed. ``lines_undetermined`` counts the lines that carried no evidence
either way (short lines of rare words); a caller that needs more reads that count. Measured limits on real pages
(lane fa-scan, probe p10 and review r1): against a ``same-extraction`` source a visual-order line of ONE or TWO
words passed in 5 of 59 tries (against an ``independent`` source 0 of 44), and a line whose words are intact but
in reversed sequence was caught in 22 of 38 tries (against an ``independent`` source 18 of 23).

**A pass does not say the transcript is exact.** Reading order is one property; letter fidelity is another. One
fidelity defect is counted here because every transcript of the renderer carries it today: the extractor emits
the two letters of the LAM-ALEF ligature in visual order (alef, lam), so a word reads with the pair transposed
while the line stays in logical order. ``lam_alef_transposed`` counts the words shown to carry a transposed pair
(with an ``independent`` source: a word absent from the source whose twin with the pair put back is a word of
the source; with any source or none: the transposed twin of a word of the built-in ``LAM_ALEF_WORDS``);
``lam_alef_intact`` counts the words shown to carry the pair as it reads. Both are lower bounds and evidence
only: they never change the verdict (whether a transposed pair refuses a transcript is an owner decision that
was open when this was written; it would refuse every Persian and Arabic transcript the renderer emits).

Comparison is made on folded keys only (compatibility forms, bidi control marks, zero-width joiners, tatweel,
vowel marks, the Arabic/Persian yeh, kaf, heh and alef variants, digit scripts); the transcript itself is never
altered. A result carries counts and line numbers, never text, so it can be written to a tracked report.

The reference text of a source file, for a caller that has only the file (the renderer):
``independent_reference(path)`` returns the logical-order text of an ``.html``/``.htm`` file (``html_text``), of an
``.mhtml``/``.mht`` web archive (``mhtml_text``: the HTML parts of the MIME container) or of a ``.txt`` file, and
``None`` for any other format; ``source_kind_of(path)`` names the matching ``source_kind``. For a PDF the caller
passes the document's own page texts, joined, with ``source_kind="same-extraction"``.

Standard library only, by contract: the scan renderer (eval/tools/render_scan_sim.py) must be able to import this
module, so this module never imports the renderer or any third-party package (pinned by its test).

    python eval/tools/rtl_transcript_check.py --transcript page.txt --source source.txt --json
    exit 0 = pass / pass-ltr, 1 = refused, 2 = usage error
"""

from __future__ import annotations

import argparse
import email
import email.policy
import json
import re
import sys
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from itertools import combinations
from pathlib import Path
from typing import Literal

#: Recorded in every pack index and render row that relied on this check; bump on any change of rule or word list.
CHECK_VERSION = "rtl-transcript-check-2"

Verdict = Literal["pass", "pass-ltr", "refused-reversed", "refused-unverified"]
Mode = Literal["none", "source", "lexicon"]
SourceKind = Literal["independent", "same-extraction"]
SOURCE_KINDS: tuple[SourceKind, ...] = ("independent", "same-extraction")

#: Share of the transcript's right-to-left words (three letters or more) that must be words of the source.
DEFAULT_MIN_COVERAGE = 0.5
#: A word shorter than this is never evidence about letter order: two-letter words collide too easily.
MIN_WORD_LETTERS = 3
#: The built-in marks (word list + fixed-place letters) decide a PAGE only with this many on the winning side.
MIN_LEXICON_HITS = 3
#: ... and a LINE with this many, unless the line has no forward evidence at all (then one reversed mark decides).
MIN_LINE_MARKS = 2
#: A line is reversed by sequence evidence only with at least this many reversed neighbour pairs ...
MIN_REVERSED_PAIRS = 2
#: ... and, against a same-extraction source, this many with not one pair in order (pairs that recur elsewhere
#: in the document are thin evidence: a list of three things recurs in another order).
MIN_REVERSED_PAIRS_SAME_EXTRACTION = 3

_LINE_BREAK = re.compile("\r\n|[\n\r\f\v\u2028\u2029]")

_BIDI_CONTROLS = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff"
)
_ZWNJ = "\u200c"
_REPLACEMENT = "\ufffd"  # what an extractor writes for a glyph it could not map
#: Letters with a fixed place in a word (compared after compatibility forms are opened, before folding).
_OPENS_A_WORD = frozenset("\u0622")  # ALEF WITH MADDA ABOVE: never the last letter
#: TEH MARBUTA, HEH WITH YEH ABOVE: never the first letter
_CLOSES_A_WORD = frozenset("\u0629\u06c0")
_GLUE = frozenset("\u200c\u200d\u0640")  # zero-width non-joiner, zero-width joiner, tatweel

_FOLD = str.maketrans(
    {
        "ي": "ی",  # ARABIC YEH -> FARSI YEH
        "ى": "ی",  # ALEF MAKSURA
        "ئ": "ی",  # YEH WITH HAMZA
        "ك": "ک",  # ARABIC KAF -> KEHEH
        "ة": "ه",  # TEH MARBUTA
        "ۀ": "ه",  # HEH WITH YEH ABOVE
        "ە": "ه",  # AE
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ٱ": "ا",
        "ؤ": "و",
        **{chr(0x06F0 + d): str(d) for d in range(10)},  # Persian digits
        **{chr(0x0660 + d): str(d) for d in range(10)},  # Arabic-Indic digits
    }
)

_FA_WORDS = (
    "است این برای شده های بود باشد دارد آنها خود هستند کشور مورد توسط بین دیگر پیش حقوق انجام تواند بسیار "
    "گرفت کرده شدند بودند دارند کنند کند باید همچنین اینکه وجود هنوز چون چند اگر ولی زیرا درباره میان تمام "
    "بیشتر قرار امروز ایران افغانستان دولت مردم زنان بشر"
)
_AR_WORDS = "هذا التي الذي على إلى كان ذلك عند حيث خلال منذ لكن أيضا بعد قبل كانت يكون"

_LAM_ALEF = "\u0644\u0627"  # the pair as it reads: lam, alef
_ALEF_LAM = "\u0627\u0644"  # the pair as an extractor emits the ligature's letters in visual order
#: A word with more alef-lam pairs than this is tried with one pair put back, or all of them, not every subset.
_MAX_PAIRS_ALL_SUBSETS = 4
_FA_LAM_ALEF_WORDS = (
    "بالا بالای بالاتر بالاترین بالاخره حالا کالا کالاها والا الان اطلاعات اطلاعاتی اسلام اسلامی انقلاب "
    "انقلابی علاوه برعلاوه اصلاحات دلایل علاقه ملاقات استقلال اخلاق اخلاقی ولایت ولایات مشکلات ملاحظه سلامتی "
    "کلاس دلار تحولات معاملات حملات تشکیلات محصولات مقالات سوالات احتمالا معمولا کاملا"
)
_AR_LAM_ALEF_WORDS = (
    "خلال العلاقات الاسلام الاول الاولى الامم الانسان الاطفال الاعلام الامن الاخرى الاخيرة الا"
)


def fold(raw: str) -> str:
    """The comparison key of one token: compatibility forms opened, marks and joiners dropped, variants folded."""
    opened = unicodedata.normalize("NFKC", raw)
    kept = [
        ch
        for ch in opened
        if ch not in _GLUE
        and ch not in _BIDI_CONTROLS
        and not unicodedata.category(ch).startswith("M")
    ]
    return "".join(kept).translate(_FOLD).casefold()


#: Folded keys of very common Persian and Arabic words, none of which reads as a word of the list backwards.
LEXICON: frozenset[str] = frozenset(fold(word) for word in (_FA_WORDS + " " + _AR_WORDS).split())

#: Folded keys of common Persian and Arabic words written with lam-alef whose twin with the pair transposed
#: (alef, lam) is no word of either language: the twin in a transcript is evidence of a transposed pair.
LAM_ALEF_WORDS: frozenset[str] = frozenset(
    fold(word) for word in (_FA_LAM_ALEF_WORDS + " " + _AR_LAM_ALEF_WORDS).split()
)
#: The same words as an extractor emits them when it transposes the pair.
LAM_ALEF_TWINS: frozenset[str] = frozenset(
    word.replace(_LAM_ALEF, _ALEF_LAM) for word in LAM_ALEF_WORDS
)


_Cls = Literal["R", "L", "N"]


@dataclass(frozen=True)
class _Token:
    cls: _Cls
    raw: str

    @property
    def key(self) -> str:
        return fold(self.raw)

    @property
    def reversed_key(self) -> str:
        """The key of the token read backwards. Reversed BEFORE folding: a lam-alef ligature is one code point
        in a visual-order line and must open into lam, alef only after the line is turned round."""
        return fold(self.raw[::-1])


def _char_class(ch: str) -> _Cls | Literal["G", "S"]:
    """R / L / N = a letter of a right-to-left script, a letter of a left-to-right script, a digit;
    G = glue (a mark, tatweel, a zero-width joiner); S = a separator."""
    if ch in _GLUE:
        return "G"
    category = unicodedata.category(ch)
    if category.startswith("M"):
        return "G"
    bidi = unicodedata.bidirectional(ch)
    if bidi in ("R", "AL"):
        return "R"
    if category == "Nd" or bidi in ("EN", "AN"):
        return "N"
    if category.startswith("L"):
        return "L"
    return "S"


def _tokens(line: str, *, split_zwnj: bool) -> Iterator[_Token]:
    """Maximal runs of one class: right-to-left letters, left-to-right letters, digits. Marks, tatweel and the
    zero-width joiners stay inside the run they follow. A word glued to a number or to a Latin word is therefore
    cut at the script boundary. With ``split_zwnj`` a zero-width non-joiner also ends a token."""
    run: list[str] = []
    run_cls: _Cls = "L"
    for ch in line:
        if ch in _BIDI_CONTROLS:
            continue
        cls = _char_class(ch)
        if cls == "G":
            if run and not (split_zwnj and ch == _ZWNJ):
                run.append(ch)
                continue
            cls = "S"  # a non-joiner that ends the token, or glue with nothing to hold on to
        if cls == "S":
            if run:
                yield _Token(run_cls, "".join(run))
                run = []
            continue
        if run and cls != run_cls:
            yield _Token(run_cls, "".join(run))
            run = []
        run_cls = cls
        run.append(ch)
    if run:
        yield _Token(run_cls, "".join(run))


def _lines(text: str) -> list[str]:
    return _LINE_BREAK.split(text)


def words_by_line(text: str, *, split_zwnj: bool = True) -> list[list[tuple[str, str]]]:
    """The check's own reading of a text, for a caller that counts something else on it: per line, its tokens
    as (class, folded key), class "R" = a right-to-left word, "L" = a left-to-right word, "N" = a number.
    With ``split_zwnj=False`` a word written with a zero-width non-joiner is one token."""
    return [
        [(token.cls, token.key) for token in _tokens(line, split_zwnj=split_zwnj)]
        for line in _lines(text)
    ]


def _pair_put_back(key: str) -> Iterator[str]:
    """The twins of ``key`` with one or more of its alef-lam pairs read as lam-alef."""
    places = [i for i in range(len(key) - 1) if key[i : i + 2] == _ALEF_LAM]
    if len(places) > _MAX_PAIRS_ALL_SUBSETS:
        chosen: Iterator[tuple[int, ...]] = iter([*((i,) for i in places), tuple(places)])
    else:
        chosen = (
            subset for size in range(1, len(places) + 1) for subset in combinations(places, size)
        )
    for subset in chosen:
        letters = list(key)
        for i in subset:
            letters[i : i + 2] = _LAM_ALEF
        yield "".join(letters)


def has_rtl(text: str) -> bool:
    """True if the text holds at least one right-to-left word of two letters or more."""
    return any(
        token.cls == "R" and len(token.key) >= 2
        for line in _lines(text)
        for token in _tokens(line, split_zwnj=True)
    )


def _lexicon_hits(tokens: Sequence[_Token]) -> tuple[int, int]:
    forward = reversed_ = 0
    for token in tokens:
        if token.cls != "R":
            continue
        if token.key in LEXICON:
            forward += 1
        elif token.reversed_key in LEXICON:
            reversed_ += 1
    return forward, reversed_


def _form(ch: str) -> str:
    """'initial' / 'medial' / 'final' / 'isolated' for an Arabic presentation form, '' for any other character."""
    decomposition = unicodedata.decomposition(ch)
    if decomposition.startswith("<"):
        return decomposition[1 : decomposition.index(">")]
    return ""


def _positional_hits(line: str, tokens: Sequence[_Token]) -> tuple[int, int]:
    """Words whose first or last letter has a fixed place: (reads forward, reads reversed). One count per word;
    a word that says both counts for neither. A line with an unmapped glyph (U+FFFD) gives no such evidence:
    the glyph cuts a word anywhere, and the fragment's last letter says nothing about the word."""
    forward = reversed_ = 0
    if _REPLACEMENT in line:
        return 0, 0
    for token in tokens:
        if token.cls != "R":
            continue
        letters = [ch for ch in token.raw if _char_class(ch) == "R"]
        if len(letters) < 2:
            continue
        first, last = letters[0], letters[-1]
        first_open = unicodedata.normalize("NFKC", first)[0]
        last_open = unicodedata.normalize("NFKC", last)[-1]
        says_forward = (
            _form(first) == "initial"
            or _form(last) == "final"
            or first_open in _OPENS_A_WORD
            or last_open in _CLOSES_A_WORD
        )
        says_reversed = (
            _form(first) == "final"
            or _form(last) == "initial"
            or first_open in _CLOSES_A_WORD
            or last_open in _OPENS_A_WORD
        )
        if says_forward and not says_reversed:
            forward += 1
        elif says_reversed and not says_forward:
            reversed_ += 1
    return forward, reversed_


_Pair = tuple[str, str]
_LineId = tuple[str, ...]


def _line_identity(tokens: Sequence[_Token]) -> _LineId:
    """What makes two lines 'the same line': their right-to-left words in sequence. Numbers and Latin words are
    left out, so a running header is one line of the document whatever page number it carries."""
    return tuple(token.key for token in tokens if token.cls == "R")


@dataclass(frozen=True)
class _SourceIndex:
    #: word -> the distinct lines (by identity) that hold it; a line repeated on forty pages is one home
    words: dict[str, frozenset[_LineId]]
    #: neighbour pair -> the distinct lines that hold it (a pair across a line break has a home of its own)
    pairs: dict[_Pair, frozenset[_LineId]]
    marks_forward: int
    marks_reversed: int

    def homes(self, word: str, *, besides: _LineId | None) -> int:
        """In how many distinct lines the word stands; ``besides`` leaves one line out of the count."""
        found = self.words.get(word, _NOWHERE)
        return len(found) - int(besides is not None and besides in found)

    def pair_homes(self, pair: _Pair, *, besides: _LineId | None) -> int:
        found = self.pairs.get(pair, _NOWHERE)
        return len(found) - int(besides is not None and besides in found)


_NOWHERE: frozenset[_LineId] = frozenset()


def _line_words(line: str, parts: Sequence[_Token]) -> set[str]:
    """The words a line holds: every part, and every word written with a zero-width non-joiner whole.
    So a transcript that kept the joiner, lost it, or turned it into a space is found either way."""
    words = {token.key for token in parts}
    words.update(token.key for token in _tokens(line, split_zwnj=False) if _ZWNJ in token.raw)
    return words


def _index_source(source_text: str) -> _SourceIndex:
    words: dict[str, set[_LineId]] = {}
    pairs: dict[_Pair, set[_LineId]] = {}
    marks_forward = marks_reversed = 0
    previous: str | None = None
    for number, line in enumerate(_lines(source_text)):
        parts = list(_tokens(line, split_zwnj=True))
        if not parts:
            continue
        keys = [token.key for token in parts]
        identity = _line_identity(parts)
        for word in _line_words(line, parts):
            words.setdefault(word, set()).add(identity)
        for pair in zip(keys, keys[1:], strict=False):
            pairs.setdefault(pair, set()).add(identity)
        if previous is not None:
            pairs.setdefault((previous, keys[0]), set()).add(("\n", str(number)))
        previous = keys[-1]
        lexicon = _lexicon_hits(parts)
        positional = _positional_hits(line, parts)
        marks_forward += lexicon[0] + positional[0]
        marks_reversed += lexicon[1] + positional[1]
    return _SourceIndex(
        words={word: frozenset(found) for word, found in words.items()},
        pairs={pair: frozenset(found) for pair, found in pairs.items()},
        marks_forward=marks_forward,
        marks_reversed=marks_reversed,
    )


@dataclass(frozen=True)
class RtlCheckResult:
    """Counts and line numbers only -- never transcript or source text."""

    verdict: Verdict
    reason: str
    mode: Mode
    source_kind: SourceKind | None
    rtl_tokens: int
    lines_judged: int
    lines_forward: int
    lines_reversed: int
    lines_undetermined: int
    reversed_lines: tuple[int, ...]
    char_forward: int
    char_reversed: int
    order_forward: int
    order_reversed: int
    lexicon_forward: int
    lexicon_reversed: int
    positional_forward: int
    positional_reversed: int
    source_coverage: float | None
    source_marks_forward: int | None
    source_marks_reversed: int | None
    replacement_chars: int
    min_coverage: float
    #: words shown to carry the lam-alef pair as it reads / transposed (lower bounds; never part of the verdict)
    lam_alef_intact: int = 0
    lam_alef_transposed: int = 0
    check_version: str = CHECK_VERSION

    @property
    def ok(self) -> bool:
        return self.verdict in ("pass", "pass-ltr")

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["reversed_lines"] = list(self.reversed_lines)
        data["ok"] = self.ok
        return data


class RtlTranscriptError(ValueError):
    """A transcript the check refused. ``result`` holds the counts; the message holds no text of the page."""

    def __init__(self, result: RtlCheckResult) -> None:
        super().__init__(f"right-to-left transcript check: {result.verdict}: {result.reason}")
        self.result = result


def check_transcript(
    transcript: str,
    source_text: str | None,
    *,
    source_kind: SourceKind = "independent",
    min_coverage: float = DEFAULT_MIN_COVERAGE,
) -> RtlCheckResult:
    """Judge the reading order of ``transcript`` against ``source_text``, the text it was made from.

    ``source_text`` may be the whole document while the transcript is one page of it. ``None`` (or a source with
    no right-to-left word) leaves only the built-in marks as evidence. ``source_kind`` says whether the source is
    logical by construction (``independent``) or the document's own extracted text (``same-extraction``); see the
    module docstring. The transcript is not modified.
    """
    if source_kind not in SOURCE_KINDS:
        raise ValueError(f"source_kind must be one of {SOURCE_KINDS}, not {source_kind!r}")
    index = _index_source(source_text) if source_text is not None and has_rtl(source_text) else None
    leave_line_out = source_kind == "same-extraction"
    # only a source that is logical by construction can say how a word is spelt
    spelling = index.words if index is not None and not leave_line_out else None
    lam_alef_intact = lam_alef_transposed = 0

    rtl_tokens = lines_judged = lines_forward = lines_undetermined = 0
    char_forward = char_reversed = order_forward = order_reversed = 0
    lexicon_forward = lexicon_reversed = positional_forward = positional_reversed = 0
    measurable = found = 0
    reversed_lines: list[int] = []

    for number, line in enumerate(_lines(transcript), start=1):
        tokens = list(_tokens(line, split_zwnj=True))
        rtl_words = [t for t in tokens if t.cls == "R" and len(t.key) >= 2]
        if not rtl_words:
            continue  # a blank line or a left-to-right line: not judged
        lines_judged += 1
        rtl_tokens += len(rtl_words)
        line_lexicon = _lexicon_hits(tokens)
        line_positional = _positional_hits(line, tokens)
        lexicon_forward += line_lexicon[0]
        lexicon_reversed += line_lexicon[1]
        positional_forward += line_positional[0]
        positional_reversed += line_positional[1]
        marks_forward = line_lexicon[0] + line_positional[0]
        marks_reversed = line_lexicon[1] + line_positional[1]

        for token in rtl_words:
            key = token.key
            if len(key) < MIN_WORD_LETTERS:
                continue
            if spelling is not None and key in spelling:
                lam_alef_intact += int(_LAM_ALEF in key)  # found in the source as it stands
            elif key in LAM_ALEF_TWINS or (
                spelling is not None and any(twin in spelling for twin in _pair_put_back(key))
            ):
                lam_alef_transposed += 1
            elif key in LAM_ALEF_WORDS:
                lam_alef_intact += 1

        line_char_forward = line_char_reversed = line_order_forward = line_order_reversed = 0
        if index is not None:
            # same-extraction: the line's own home in the source (and every repeat of it) vouches for nothing
            own = _line_identity(tokens) if leave_line_out else None

            for token in rtl_words:
                key, backwards = token.key, token.reversed_key
                if len(key) < MIN_WORD_LETTERS:
                    continue
                measurable += 1
                found += int(key in index.words)  # coverage: is the page tied to this source at all
                if key == backwards:
                    continue  # a palindrome
                homes_forward = index.homes(key, besides=own)
                homes_reversed = index.homes(backwards, besides=own)
                if leave_line_out:
                    # the document is its own reference: the direction most of its lines give the word wins
                    is_forward, is_reversed = (
                        homes_forward > homes_reversed,
                        homes_reversed > homes_forward,
                    )
                else:
                    # a logical source: a word found in it reads forward; found both ways it counts for neither
                    is_forward = homes_forward > 0 and homes_reversed == 0
                    is_reversed = homes_reversed > 0 and homes_forward == 0
                line_char_forward += int(is_forward)
                line_char_reversed += int(is_reversed)

            keys = [t.key for t in tokens]
            for left, right in zip(keys, keys[1:], strict=False):
                if left == right:
                    continue
                in_order = index.pair_homes((left, right), besides=own) > 0
                in_reverse = index.pair_homes((right, left), besides=own) > 0
                if in_order == in_reverse:
                    continue
                if in_order:
                    line_order_forward += 1
                else:
                    line_order_reversed += 1

        char_forward += line_char_forward
        char_reversed += line_char_reversed
        order_forward += line_order_forward
        order_reversed += line_order_reversed

        letters_reversed = line_char_reversed >= 1 and line_char_reversed > line_char_forward
        if leave_line_out:
            sequence_reversed = (
                line_order_reversed >= MIN_REVERSED_PAIRS_SAME_EXTRACTION
                and line_order_forward == 0
            )
        else:
            sequence_reversed = (
                line_order_reversed >= MIN_REVERSED_PAIRS
                and line_order_reversed > line_order_forward
            )
        marks_say_reversed = (
            marks_reversed >= MIN_LINE_MARKS and marks_reversed > marks_forward
        ) or (
            # one reversed mark decides only where nothing on the line reads forward: a single mark can be an
            # extractor's cut through a word ("...alef-madda | rest"), and such a line still has forward words
            index is not None
            and marks_reversed >= 1
            and marks_forward == 0
            and line_char_forward == 0
        )
        if letters_reversed or sequence_reversed or marks_say_reversed:
            reversed_lines.append(number)
        elif line_char_forward >= 1 or line_order_forward >= 1 or marks_forward >= 1:
            lines_forward += 1
        else:
            lines_undetermined += 1

    coverage = round(found / measurable, 4) if index is not None and measurable else None
    mode: Mode = "none" if rtl_tokens == 0 else ("source" if index is not None else "lexicon")
    page_marks_forward = lexicon_forward + positional_forward
    page_marks_reversed = lexicon_reversed + positional_reversed

    def result(verdict: Verdict, reason: str) -> RtlCheckResult:
        return RtlCheckResult(
            verdict=verdict,
            reason=reason,
            mode=mode,
            source_kind=source_kind if index is not None else None,
            rtl_tokens=rtl_tokens,
            lines_judged=lines_judged,
            lines_forward=lines_forward,
            lines_reversed=len(reversed_lines),
            lines_undetermined=lines_undetermined,
            reversed_lines=tuple(reversed_lines),
            char_forward=char_forward,
            char_reversed=char_reversed,
            order_forward=order_forward,
            order_reversed=order_reversed,
            lexicon_forward=lexicon_forward,
            lexicon_reversed=lexicon_reversed,
            positional_forward=positional_forward,
            positional_reversed=positional_reversed,
            source_coverage=coverage,
            source_marks_forward=index.marks_forward if index is not None else None,
            source_marks_reversed=index.marks_reversed if index is not None else None,
            replacement_chars=transcript.count(_REPLACEMENT),
            min_coverage=min_coverage,
            lam_alef_intact=lam_alef_intact,
            lam_alef_transposed=lam_alef_transposed,
        )

    if rtl_tokens == 0:
        return result("pass-ltr", "no right-to-left word: passed through unjudged")
    if reversed_lines:
        return result(
            "refused-reversed",
            f"{len(reversed_lines)} of {lines_judged} judged line(s) read reversed",
        )
    if page_marks_reversed >= MIN_LEXICON_HITS and page_marks_reversed > page_marks_forward:
        return result(
            "refused-reversed",
            "the built-in marks (word list, fixed-place letters) read reversed over the page "
            f"({page_marks_reversed} backwards, {page_marks_forward} forwards)",
        )
    if index is None:
        if page_marks_forward >= MIN_LEXICON_HITS:
            return result(
                "pass", "no source text: certified by the word list and fixed-place letters alone"
            )
        return result(
            "refused-unverified",
            "no source text and too few built-in marks "
            f"({page_marks_forward} forwards, {page_marks_reversed} backwards)",
        )
    if index.marks_reversed >= MIN_LEXICON_HITS and index.marks_reversed > index.marks_forward:
        return result(
            "refused-unverified",
            "the source text itself reads reversed by the word list and fixed-place letters "
            f"({index.marks_reversed} backwards, {index.marks_forward} forwards): it certifies nothing",
        )
    if leave_line_out and index.marks_forward < MIN_LEXICON_HITS:
        return result(
            "refused-unverified",
            "a same-extraction source has no outside reference, and the document shows too few marks of the "
            f"word list and fixed-place letters to say it reads forward ({index.marks_forward} forwards)",
        )
    if coverage is not None and coverage < min_coverage:
        return result(
            "refused-unverified",
            f"source coverage {coverage} is below {min_coverage}: the transcript is not tied to this source",
        )
    if lines_forward == 0:
        return result("refused-unverified", "no line carries forward evidence")
    return result(
        "pass", f"{lines_forward} of {lines_judged} judged line(s) read forward, none reversed"
    )


def require_logical_order(
    transcript: str,
    source_text: str | None,
    *,
    source_kind: SourceKind = "independent",
    min_coverage: float = DEFAULT_MIN_COVERAGE,
) -> str:
    """Return ``transcript`` itself, unchanged, when the check passes; raise ``RtlTranscriptError`` otherwise.

    A left-to-right transcript is passed through unchanged without being judged."""
    result = check_transcript(
        transcript, source_text, source_kind=source_kind, min_coverage=min_coverage
    )
    if not result.ok:
        raise RtlTranscriptError(result)
    return transcript


# ---------------------------------------------------------------------------------------------------------------------
# The reference text of a source file
# ---------------------------------------------------------------------------------------------------------------------

_SKIPPED = frozenset({"script", "style", "noscript", "template", "svg", "math"})
_BLOCKS = frozenset(
    {
        "address", "article", "aside", "blockquote", "br", "caption", "dd", "div", "dl", "dt", "figcaption",
        "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol",
        "p", "pre", "section", "table", "tbody", "td", "tfoot", "th", "thead", "title", "tr", "ul",
    }
)  # fmt: skip
_HTML_SUFFIXES = (".html", ".htm")
_MHTML_SUFFIXES = (".mhtml", ".mht")
_TEXT_SUFFIXES = (".txt",)


class _TextOfHtml(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED:
            self._skip_depth += 1
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)


def html_text(html: str) -> str:
    """The readable text of an HTML document in document order, one block per line. This is the logical-order
    reference of an HTML source: it never went through a renderer or a PDF extractor. It is a superset of what
    is printed (hidden elements included), which is what a vocabulary reference needs."""
    parser = _TextOfHtml()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line)


def mhtml_text(data: bytes) -> str:
    """The readable text of a web archive (.mhtml): the ``html_text`` of every HTML part of the MIME container,
    in the container's order. The container's raw bytes are not readable text (parts are base64 or
    quoted-printable), so they are never a reference themselves."""
    message = email.message_from_bytes(data, policy=email.policy.default)
    texts: list[str] = []
    for part in message.walk():
        if part.get_content_type() != "text/html":
            continue
        content = part.get_content()
        if isinstance(content, bytes):
            content = content.decode("utf-8", errors="replace")
        texts.append(html_text(str(content)))
    return "\n".join(text for text in texts if text)


def source_kind_of(path: Path) -> SourceKind:
    """``independent`` for a source file whose own text is logical by construction (HTML, web archive, plain
    text); ``same-extraction`` for anything else (a PDF: its only reference is its own extracted text)."""
    suffix = path.suffix.lower()
    if suffix in _HTML_SUFFIXES + _MHTML_SUFFIXES + _TEXT_SUFFIXES:
        return "independent"
    return "same-extraction"


def independent_reference(path: Path) -> str | None:
    """The logical-order reference text of a source file, or ``None`` when its format has none.

    HTML and plain text are read as UTF-8 (undecodable bytes replaced: a file in another encoding yields a
    reference the transcript is not tied to, and the check then refuses it as unverified rather than pass it).
    For ``None`` (a PDF) the caller passes the document's own page texts, joined, as ``source_text`` with
    ``source_kind="same-extraction"``."""
    suffix = path.suffix.lower()
    if suffix in _HTML_SUFFIXES:
        return html_text(path.read_text(encoding="utf-8", errors="replace"))
    if suffix in _MHTML_SUFFIXES:
        return mhtml_text(path.read_bytes())
    if suffix in _TEXT_SUFFIXES:
        return path.read_text(encoding="utf-8", errors="replace")
    return None


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Refuse a transcript whose right-to-left reading order is reversed. Prints counts, never text."
    )
    parser.add_argument("--transcript", type=Path, required=True, help="UTF-8 transcript file")
    parser.add_argument(
        "--source",
        type=Path,
        default=None,
        help="UTF-8 text the transcript was made from (omit: the built-in marks are the only evidence)",
    )
    parser.add_argument(
        "--source-kind",
        choices=SOURCE_KINDS,
        default="independent",
        help="independent = logical by construction (HTML/plain text); same-extraction = the PDF's own text",
    )
    parser.add_argument("--min-coverage", type=float, default=DEFAULT_MIN_COVERAGE)
    parser.add_argument(
        "--json", action="store_true", help="print the full result as one JSON object"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    transcript = args.transcript.read_text(encoding="utf-8")
    source = args.source.read_text(encoding="utf-8") if args.source is not None else None
    outcome = check_transcript(
        transcript, source, source_kind=args.source_kind, min_coverage=args.min_coverage
    )
    if args.json:
        print(json.dumps(outcome.to_dict(), ensure_ascii=False, sort_keys=True))
    else:
        print(f"{outcome.verdict}: {outcome.reason}")
    return 0 if outcome.ok else 1


if __name__ == "__main__":
    sys.exit(main())
