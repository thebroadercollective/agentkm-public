"""R-CITE (OI-1304, D-3204): claims inside REFERENCE ENTRIES are not minted. Rule r2 (DESIGN-RCITE-r2, D-3228), as
amended by r2.1 (DESIGN-RCITE-r2.1, D-3265).

**The class.** A bibliography, reference list or works-cited list states facts about the CITED WORK, never about an
author's name, a city or a publisher. The unit cutter splits an entry at '. ' (year, title and venue become units that
name no subject), the extraction prompt files each unit's value under the nearest name, and the support validator
accepts it. The resolve stage then mints an author's surname as an entity "described as a 2015 publication", and the
same happens to publisher cities, institutes and conferences. Design: /home/user/km-runs/s147/oi1304/ANSWER.txt
section 3; the rule: /home/user/km-runs/s147/refcite/DESIGN-RCITE-r2.txt (+ ANNEX).

**FAIL OPEN.** Entries are a CLOSED class, prose an open one: r2 describes the closed class completely and never
describes prose. Anything not positively and wholly an entry is kept; a false drop is worse than a miss.

**When a line is an entry** (:func:`parse_candidate`). A candidate is read left to right by ONE style's field sequence
(:data:`FORMS`: APA and its colon / comma variants, Persian, Arabic; Chicago author-date and notes-bibliography; MLA;
Harvard; Vancouver; IEEE; GOST 7.1 / R 7.0.5; GB/T 7714 numeric and author-year; Japanese) and must be consumed to its
last character (E1: residue = not an entry; a field counts only at its position). It OPENS with a personal-name author
list in a closed shape (E2: the first name has an initial or an inverting comma, or is 2-4 Han characters, or an
Arabic-script name + '،'; no personal head = not a candidate), which ends at a delimiter the style puts before a title
(E3; the no-delimiter forms -- Harvard 'Velt K (2015) Title', GOST 'Тальнов И. П. Заглавие' -- count only strong with
a capitalised title; GOST's on one line only, the bracketed-date form may be joined like a delimited one, E3.1).
Exactly one date field at the style's position, date material only (E4: a page, chapter or word inside the date
brackets makes it a citation). Free text stands in at most three slots -- TITLE, then CONTAINER and / or PUBLISHER --
each opening like a slot (a capital, a quote or title bracket, or an uncased letter), closed by its style's delimiter,
length-capped, holding no year and no URL (E5); every other field is TYPED (volume / issue / pages, page count,
edition, type code, 'In:' and '//' leads, editor role, DOI / ISBN / ISSN / URL, access date, an EVENT, and the imprint
pair 'Place: Publisher', typed by structure: O2). STRONG = a typed field after the title; WEAK = a further slot and no
typed field; head + date + title alone is no entry (E6). Shapes are read on the folded line (:func:`fold_line`, plus a
1:1 full-width punctuation map and collapsed spaces): E7.

**Lines** (:func:`_line_units`). A candidate starts only at a line whose start satisfies E2 (J1). At the first line end
where the text so far is an entry, strong or weak, it is CLOSED (J2): no later line joins it. Only an UNFINISHED
candidate (it ran out of text mid-sequence) takes the next line, when that is content and does not open a head of its
own, up to :data:`MAX_JOIN_LINES`; the joined text must then be a STRONG entry at a line end with zero residue, else no
line of it is an entry (J3; its cost X2 is accepted on record, D-3228 O1). Where the candidate ends (a blank line, a
head line, a heading, the end) its last slot closes there.

**r2.1** (DESIGN-RCITE-r2.1). E2.1: in the APA and Harvard head families two names may be joined by one space after
an initial's stop ('Velt, K. Doran, P.'). E3.1: the bracketed-date no-delimiter form is joined like a delimited one.
J2.1: a line end where a no-delimiter text reads complete closes the candidate at either tier. J2.2: an unstopped
imprint pair at a line end is a legal end in every style. E5.1: in the title, a dotted initialism's stop before a digit
or a lower-case letter may also run on to the next closer. E4.1: the entry's own year may stand again only as a
container's last token before an EVENT ('Place[ (CC)][,] D[-D] Month[ Year]') and inside it, in two tails (T1 '[In
]Container[ Y], EVENT.', T2 'EVENT. [pages, ]Publisher. SERIAL'); ISSN is typed. R1.1: for a date at the head, '. ' and
no delimiter after the bracket are one signature class for the count.

**Runs** (R1, :func:`_arms`). A drop needs two of LINE (strong), COUNT (>= 3 consecutive entries of one style
signature class = head order, date position, head-end delimiter, R1.1; blank lines and furniture ignored; at most ONE
non-entry line between two entries) and HEADING (a whole heading line or section-path leaf of
:data:`HEADING_LEXICON`): arm A (line + count) a counted sequence trimmed to begin and end on strong entries, still
>= 3: its entries; arm B (line + heading) each strong entry in a heading's scope (ended by the next heading, ToC line,
section change, or the second non-entry in a row); arm C (count + heading) >= 3 consecutive same-class entries in that
scope. Drops are per
entry (its FIELD HULL: first field start to its last character, bullet and marker outside), never a run's hull.

**The rule** (:func:`plan_exclusions`, at resolve's staging choke point, in EVERY lever state): a staged claim whose
value anchor (else its whole span) AND cited span lie inside the field hull of ONE entry is not minted (D1); a staged
relation whose quote locates and every place it stands lies inside entries is dropped (D2; both stages consume the
combined view in :mod:`km.claims.staged_filters`). The decision is APPLIED only when the km.toml-only lever ``[claims].reference_entry_drop``
(strict bool, code default FALSE) is true; with it off the staged list is returned UNCHANGED (the same object) and
MINTING is today's byte for byte (the store is not: an indexed chunk read and the census row are new in both states).
A census row (``claim.reference_entry_drop``, counts and ids only) is written for every resolved document in both
states: entries by tier / arm / style signature / script / single or joined, near-entries kept by the first property
that failed, would-drop claims by field role and with the cited WORK as subject (D4).

**What it cannot reach** (each a MISS, kept as today): entries with no personal head (corporate, anonymous, title-led,
designation-led: standards and acts), undated entries, weak entries outside arm C and not between strong ones, unheaded
lists of one or two, mixed style signatures, entries over 4 lines, a DOI wrapped below a finished entry, no-delimiter
forms with a lower-case title or in an uncased script, lost punctuation, styles and words the shapes lack, footnote
citations. CANNOT TELL (dropped): X1 text field for field an entry of a style under run evidence, X2 an unfinished
candidate whose following lines complete it exactly (D-3228). Resolve is insert-only: switching on removes nothing
already minted; reversal = lever off + re-resolve (the payloads are untouched).

**The narrow rule** (R-147-258; OI-1304's follow-up) has its own lever, ``[claims].reference_subject_drop`` (same kind,
default FALSE): of the claims D1 finds, only those that file the cited work's title, date or source under the entry's
author, place or publisher (:mod:`km.claims.reference_subject`). It drops no relation. Its would-drop census is the
``subject`` block of the same row.
"""

from __future__ import annotations

import bisect
import hashlib
import logging
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text as sqltext

from km.claims import reference_subject
from km.claims.staged_filters import Positions, exclude
from km.common.config import ConfigError, cfg_value

log = logging.getLogger(__name__)

#: The km.toml key, dotted. ``claims.`` is outside the admin-editable sets: km.toml + a full restart only.
CONFIG_KEY = "claims.reference_entry_drop"
#: Code default: OFF (today's minting byte for byte).
DROP_DEFAULT: bool = False
#: The narrow rule's own key (R-147-258) and its default: OFF (km.claims.reference_subject; it drops no relation).
SUBJECT_KEY = "claims.reference_subject_drop"
SUBJECT_DEFAULT: bool = False
#: Stamped into every census row.
DETECTOR_VERSION = "r-cite-v2.1"
#: ONE audit row per resolved document, in every lever state.
AUDIT_ACTION = "claim.reference_entry_drop"
#: The instrumented-events class: one info row per resolved document that DROPPED >= 1 claim (lever on only).
DEGRADATION_CLASS = "claims.reference_entry_drop"
#: Bounded ids on the census row.
MAX_EXAMPLES = 6
#: Ids of the narrow rule kept on the census row (the count is exact beyond it).
MAX_SUBJECT_IDS = 100

#: Entries in a row that make a count (R1).
MIN_RUN_ENTRIES = 3
#: Lines one candidate may span (J3).
MAX_JOIN_LINES = 4
#: Longer candidates are never entries (and bound every shape's input).
MAX_ENTRY_CHARS = 1000
#: A longer line is read as plain content with no shape (never a candidate, a heading or a join): bounds every regex.
MAX_LINE_CHARS = MAX_ENTRY_CHARS
#: Non-entry lines that may stand between two entries of one count (R1).
MAX_BRIDGE_LINES = 1
#: Parse steps one candidate may take over every style (bounds the backtracking; exhausted = not an entry).
PARSE_BUDGET = 6000

ARM_CONSECUTIVE = "consecutive"  # arm A: line + count
ARM_HEADING = "heading"  # arm B: line + heading
ARM_HEADED_COUNT = "heading_count"  # arm C: count + heading

# --------------------------------------------------------------------------- the lever


def drop_enabled(cfg: Mapping | None) -> bool:
    """``[claims].reference_entry_drop``: ABSENT => False. A non-boolean raises :class:`ConfigError` in either state
    (a quoted ``"false"`` is truthy and would silently switch the drop on)."""
    return _strict(cfg, CONFIG_KEY, DROP_DEFAULT)


def subject_drop_enabled(cfg: Mapping | None) -> bool:
    """``[claims].reference_subject_drop``: ABSENT => False; STRICT like :func:`drop_enabled`."""
    return _strict(cfg, SUBJECT_KEY, SUBJECT_DEFAULT)


def _strict(cfg: Mapping | None, key: str, default: bool) -> bool:
    value = cfg_value(dict(cfg or {}), key, default)
    if not isinstance(value, bool):
        raise ConfigError(
            f"{key} must be a TOML boolean, got {value!r} ({type(value).__name__}): a quoted "
            "'false' is truthy and would silently switch the reference-entry drop ON"
        )
    return value


# --------------------------------------------------------------------------- folding

_DIGITS = str.maketrans(
    {
        **{chr(0x06F0 + i): str(i) for i in range(10)},  # Persian
        **{chr(0x0660 + i): str(i) for i in range(10)},  # Arabic-Indic
        **{chr(0x0966 + i): str(i) for i in range(10)},  # Devanagari
        **{chr(0xFF10 + i): str(i) for i in range(10)},  # full-width
        "\u00a0": " ",
        "\u202f": " ",
        "\u2009": " ",
    }
)
#: bidi / zero-width / soft-hyphen marks (the collapsed_rows set plus U+00AD).
_MARKS_RE = re.compile("[\u00ad\u061c\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$")


def fold_line(line: str) -> str:
    """The line the shapes read: marks removed, digits folded to ASCII, a table row read as its cells."""
    s = _MARKS_RE.sub("", line).translate(_DIGITS)
    st = s.strip()
    if st.startswith("|"):
        cells = [c.strip() for c in st.strip("|").split("|")]
        s = " ".join(c for c in cells if c)
    return s


def fold_map(line: str) -> tuple[str, list[int]]:
    """:func:`fold_line` with an index map: ``(folded, pos)`` where ``pos[i]`` is the offset in ``line`` of the
    folded character ``i`` (``fold_line(line) == folded``)."""
    keep = [(i, ch) for i, ch in enumerate(line) if not _MARKS_RE.match(ch)]
    s = "".join(ch for _i, ch in keep).translate(_DIGITS)
    idx = [i for i, _ch in keep]
    st = s.strip()
    if not st.startswith("|"):
        return s, idx
    lead = len(s) - len(s.lstrip())
    body_s, body_i = s[lead : lead + len(st)], idx[lead : lead + len(st)]
    # st.strip("|"): drop leading / trailing bars
    a, b = 0, len(body_s)
    while a < b and body_s[a] == "|":
        a += 1
    while b > a and body_s[b - 1] == "|":
        b -= 1
    out_c: list[str] = []
    out_i: list[int] = []
    start = a
    for k in range(a, b + 1):
        if k == b or body_s[k] == "|":
            cell = body_s[start:k]
            cl = len(cell) - len(cell.lstrip())
            cr = len(cell.rstrip())
            if cr > cl:
                if out_c:
                    out_c.append(" ")
                    out_i.append(body_i[start + cl])
                out_c.extend(cell[cl:cr])
                out_i.extend(body_i[start + cl : start + cr])
            start = k + 1
    return "".join(out_c), out_i


#: The detector's own 1:1 view on top of :func:`fold_line` (E7; annex A4: full-width punctuation changes no decision).
_WIDTH = str.maketrans(
    {**{chr(c): chr(c - 0xFEE0) for c in range(0xFF01, 0xFF5F)}, "\u3002": ".", "\u3000": " "}
)


def _view(line: str) -> tuple[str, list[int]]:
    """The folded line with full-width punctuation mapped 1:1 and runs of white space collapsed to one space,
    stripped; with its index map into ``line``."""
    s, idx = fold_map(line)
    s = s.translate(_WIDTH)
    out_c: list[str] = []
    out_i: list[int] = []
    for ch, i in zip(s, idx, strict=True):
        if ch.isspace():
            if out_c and out_c[-1] != " ":
                out_c.append(" ")
                out_i.append(i)
            continue
        out_c.append(ch)
        out_i.append(i)
    while out_c and out_c[-1] == " ":
        out_c.pop()
        out_i.pop()
    return "".join(out_c), out_i


# --------------------------------------------------------------------------- the lexicon

#: Whole-line reference headings (casefolded; numbering, markdown marks and trailing punctuation aside).
HEADING_LEXICON: frozenset[str] = frozenset(
    {
        # en
        "references",
        "reference",
        "reference list",
        "references cited",
        "literature cited",
        "cited literature",
        "bibliography",
        "selected bibliography",
        "select bibliography",
        "works cited",
        "literature",
        "references and notes",
        "further reading",
        "sources cited",
        # de / nl / scandinavian / pl / cs
        "literaturverzeichnis",
        "literatur",
        "quellenverzeichnis",
        "quellen- und literaturverzeichnis",
        "literatuur",
        "literatuurlijst",
        "referenties",
        "litteratur",
        "litteraturliste",
        "referanser",
        "bibliografi",
        "bibliografie",
        "piśmiennictwo",
        "literatura",
        "seznam literatury",
        "použitá literatura",
        # it / fr / es / pt
        "bibliografia",
        "riferimenti bibliografici",
        "riferimenti",
        "bibliographie",
        "références",
        "références bibliographiques",
        "bibliografía",
        "referencias",
        "referencias bibliográficas",
        "obras citadas",
        "referências",
        "referências bibliográficas",
        # ru / uk
        "литература",
        "список литературы",
        "список литературных источников",
        "библиографический список",
        "библиография",
        "список использованных источников",
        "список использованной литературы",
        "использованная литература",
        "литературные источники",
        "список джерел",
        "література",
        "список використаних джерел",
        # zh / ja / ko
        "参考文献",
        "参考资料",
        "參考文獻",
        "参考書目",
        "引用文献",
        "引用・参考文献",
        "참고문헌",
        # fa / ar / tr
        "منابع",
        "فهرست منابع",
        "منابع و مآخذ",
        "کتابنامه",
        "مراجع",
        "المراجع",
        "المصادر",
        "قائمة المراجع",
        "المصادر والمراجع",
        "قائمة المصادر والمراجع",
        "kaynakça",
        "kaynaklar",
    }
)
#: Folded as every input line is (review r1 M2: a mark in a lexicon word would never match the folded input).
HEADING_LEXICON = frozenset(_MARKS_RE.sub("", w) for w in HEADING_LEXICON)

_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s")
_HEADING_STRIP_RE = re.compile(
    r"^\s{0,3}(?:#{1,6}\s*)?[*_]{0,3}\s*"
    r"(?:(?:\d{1,2}(?:\.\d{1,2}){0,3}\.?|[IVXLC]{1,6}\.|[A-Z]\.|§\s*\d{1,3})\s+)?"
)
_HEADING_TAIL_RE = re.compile(r"[\s*_.:：。]+$")


def lexicon_sha256() -> str:
    """Digest of the heading lexicon and the detector version: an edit is visible on every census row."""
    body = "\n".join((DETECTOR_VERSION, *sorted(HEADING_LEXICON)))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def heading_key(line: str) -> str:
    """A heading line's lexicon key: markdown marks, numbering and trailing punctuation aside, casefolded."""
    s = _HEADING_STRIP_RE.sub("", fold_line(line))
    s = _HEADING_TAIL_RE.sub("", s)
    return " ".join(s.split()).casefold()


def is_reference_heading(line: str) -> bool:
    """True when the WHOLE line is a reference heading of the lexicon (a TOC line with a page number is not)."""
    if len(line) > 80:
        return False
    return heading_key(line) in HEADING_LEXICON


def section_is_reference(section_path: str | None) -> bool:
    """True when the section path's LEAF is a reference heading of the lexicon."""
    if not section_path:
        return False
    leaf = section_path.split(" > ")[-1]
    return is_reference_heading(leaf)


# --------------------------------------------------------------------------- the closed shapes (E2-E5)

_UPPER = "".join(
    sorted({ch for ch in map(chr, range(0x41, 0x530)) if ch.isalpha() and ch.isupper()})
)
_UP = "[" + re.escape(_UPPER) + "]"
_LW = r"[^\W\d_]"
_HAN = "\u3400-\u4dbf\u4e00-\u9fff"
#: Arabic-script LETTERS (no Arabic comma U+060C, semicolon, question mark, digits or full stop U+06D4)
_ARL = "\u0621-\u064a\u064b-\u065f\u066e-\u06d3\u06d5\u06fa-\u06fc\ufb50-\ufdff\ufe70-\ufefc"

_SUR = rf"{_UP}{_LW}+(?:[-'’]{_LW}+)*"
_INI = rf"{_UP}{_LW}?\."
_INIS = rf"{_INI}(?:[ \-]{{0,2}}{_INI}){{0,3}}"
_ININD = rf"{_UP}{{1,3}}(?![^\W\d_])"
_GIV = rf"{_UP}{_LW}+(?:-{_UP}{_LW}+)?"
_ARW = rf"[{_ARL}]{{2,}}"
_ARN = rf"{_ARW}(?: {_ARW}){{0,2}} ?، ?(?:[{_ARL}]{{1,2}}\.|{_ARW}(?: {_ARW})?)"
_AND = r"(?:and|und|y|e|et|и|і|та|og|och|en|i|ve|و|&)"
_JOIN = rf"(?:,? {_AND} |, |; |/|، )"
_ETAL = (
    r"(?:,? (?:et al\.|u\. ?a\.|и др\.|\[и др\.\]|та ін\.|y otros|e outros|e altri|et coll\.|\[et al\.\]|"
    r"و همکاران|وآخرون|و آخرون))"
)
#: E2.1 (r2.1): in the APA and Harvard head families two names may be joined by ONE space when the first ends in an
#: initial's stop and the second is 'Surname, I.' with its own inverting comma and initial ('Velt, K. Doran, P.')
_SPJ = rf"(?<=\.) (?={_SUR}, {_INI})"
_HAN_NAME = rf"[{_HAN}]{{2,4}}"
_CAPS_NAME = r"[A-Z][A-Z'\-]{1,30} [A-Z]{1,3}(?![^\W\d_])"

#: The head (E2) of each style family: an author list in a closed shape, consumed whole (greedy), then its et al.
_HEADS: dict[str, re.Pattern[str]] = {
    # APA, its colon / comma variants, Persian, Arabic: inverted names with an initial / a given name, or 'Surname I.'
    "apa": re.compile(
        rf"(?:{_SUR}, {_INIS}|{_SUR}, {_GIV}(?: {_INI})?|{_SUR} {_INIS}|{_ARN})"
        rf"(?:(?:{_JOIN}|{_SPJ})(?:{_SUR}, {_INIS}|{_SUR}, {_GIV}(?: {_INI})?|{_SUR} {_INIS}|{_ARN})){{0,20}}"
        rf"{_ETAL}?"
    ),
    # Chicago / MLA: the first name inverted, later names in natural order after a joiner
    "chicago": re.compile(
        rf"(?:{_SUR}, {_GIV}(?: (?:{_GIV}|{_INI}))?|{_SUR}, {_INIS})"
        rf"(?:(?:,? {_AND} |, )(?:{_GIV}(?: {_INI})? {_SUR}|{_INIS} {_SUR}|{_SUR}, {_GIV}|{_SUR}, {_INIS})){{0,20}}"
        r"(?:,? et al\.?)?"
    ),
    "harvard": re.compile(
        rf"(?:{_SUR}, {_INIS}|{_SUR} {_INIS}|{_SUR} {_ININD})"
        rf"(?:(?:,? {_AND} |, |{_SPJ})(?:{_SUR}, {_INIS}|{_SUR} {_INIS}|{_SUR} {_ININD})){{0,20}}{_ETAL}?"
    ),
    "vancouver": re.compile(rf"{_SUR} {_ININD}(?:, {_SUR} {_ININD}){{0,30}}(?:,? et al\.?)?"),
    "ieee": re.compile(
        rf"{_INIS} ?{_SUR}(?:(?:,? {_AND} |, ){_INIS} ?{_SUR}){{0,20}}(?: et al\.)?"
    ),
    "gost": re.compile(
        rf"{_SUR} {_INIS}(?:, (?:{_SUR} {_INIS}|{_INIS} {_SUR})){{0,10}}(?: \[?(?:и др|et al|та ін)\.\]?)?"
    ),
    "gbt": re.compile(
        rf"(?:{_HAN_NAME}|{_CAPS_NAME})(?:, ?(?:{_HAN_NAME}|{_CAPS_NAME})){{0,20}}(?:, ?(?:等|et al\.?))?"
    ),
    "ja": re.compile(rf"{_HAN_NAME}(?:[・、]{_HAN_NAME}){{0,10}}(?:ほか|他|等)?"),
}
#: A Han head opens a candidate only when a head delimiter follows it (a sentence in Chinese is no head)
_HAN_HEAD_END = re.compile(r"[.,(・、]| \(|ほか|他|等|$")
#: what may follow a head that does not end in a full stop: a delimiter, an opening bracket or quote, or the end
_HEAD_FOLLOW = re.compile(r"$|[.,;:(\[\"'“‘«]| [(\[\"'“‘«]")

_YEAR = r"(?:1[0-9]{3}|20[0-9]{2}|21[0-9]{2})"
_ERA = r"(?: ?(?:هـ|ه\.ش\.|ه\. ش\.|ه\.ق\.|ه\. ق\.|ش\.|ق\.|م|г\.|年|AD|CE))?"
_MONTH = (
    r"(?:Jan(?:uary|\.)?|Feb(?:ruary|\.)?|Mar(?:ch|\.)?|Apr(?:il|\.)?|May|June?|July?|Aug(?:ust|\.)?|"
    r"Sep(?:t(?:ember|\.)?|\.)?|Oct(?:ober|\.)?|Nov(?:ember|\.)?|Dec(?:ember|\.)?)"
)
#: E4: the date field holds date material ONLY (a year, a letter suffix, an era mark, a second year of another
#: calendar or edition, month / day); anything else inside the brackets is residue
_DATE_IN = rf"{_YEAR}(?:-[01]\d-[0-3]\d)?[a-z]?{_ERA}(?:/{_YEAR}{_ERA}| \[{_YEAR}\])?(?:, {_MONTH}(?: [0-3]?\d)?)?"
_DATE_TAIL = rf"(?:{_MONTH} )?{_YEAR}[a-z]?{_ERA}"
_YEAR_TOKEN_RE = re.compile(rf"(?<!\d){_YEAR}(?!\d)")

_PAGES = r"[A-Za-z]?\d{1,6}(?: ?[-–—] ?[A-Za-z]?\d{1,6})?"
_PPLEAD = r"(?:pp?\.|S\.|[СсC]\.|стр\.|págs?\.|ص\.|صص\.|P\.|s\.)"
_URL_LEAD = (
    r"(?:(?:URL|Available(?: at| from)?|Retrieved from|Режим доступа|Disponible en|Disponível em|Abgerufen unter|"
    r"Consulté sur|\[Online\]\. Available|Online)(?: ?:)? )?"
)
_URL_BODY = r"(?:https?://|www\.)[^\s]+?(?=[.,;]?(?: |$))"
_DOI = r"(?:doi: ?|DOI:? ?|https?://(?:dx\.)?doi\.org/)10\.\d{4,9}/[^\s]+?(?=[.,;]?(?: |$))"
_EDROLE = (
    r"(?:\((?:Eds?|eds?|Hrsg|Hg|éds?|coord|org|comp|ред)\.?\)|\(a cura di\)|, editors?|, Eds?\.)"
)
_EDNAME = (
    rf"(?:{_INIS} ?{_SUR}|{_GIV}(?: {_INI})? {_SUR}|{_SUR} {_ININD}|{_SUR}, {_INIS}|{_SUR} {_INIS})"
)
_EDNAMES = rf"{_EDNAME}(?:,? {_AND} {_EDNAME}){{0,6}}"

#: E4.1's EVENT month lexicon (r2.1): the month names of the cased generator languages (en de es it fr pt ru uk;
#: ru / uk nominative and the genitive a day takes), either initial case, en also abbreviated. It only ADDS: the date
#: field's own _MONTH is unchanged; an uncased script's event is a miss.
_EVENT_MONTH_NAMES = (
    "January February March April May June July August September October November December "
    "Januar Jänner Februar März Mai Juni Juli Oktober Dezember "
    "enero febrero marzo abril mayo junio julio agosto septiembre setiembre octubre noviembre diciembre "
    "gennaio febbraio aprile maggio giugno luglio settembre ottobre dicembre "
    "janvier février mars avril mai juin juillet août septembre octobre novembre décembre "
    "janeiro fevereiro março maio junho julho setembro outubro novembro dezembro "
    "январь февраль март апрель май июнь июль август сентябрь октябрь ноябрь декабрь "
    "января февраля марта апреля мая июня июля августа сентября октября ноября декабря "
    "січень лютий березень квітень травень червень липень серпень вересень жовтень листопад грудень "
    "січня лютого березня квітня травня червня липня серпня вересня жовтня листопада грудня"
).split()
_EVENT_MONTH_ABBR = "Jan Feb Mar Apr Jun Jul Aug Sep Sept Oct Nov Dec".split()


def _either_case(word: str) -> str:
    return f"[{word[0].upper()}{word[0].lower()}]{re.escape(word[1:])}"


_EVENT_MONTH = (
    "(?:"
    + "|".join(
        [_either_case(w) for w in sorted(set(_EVENT_MONTH_NAMES), key=len, reverse=True)]
        + [_either_case(w) + r"\.?" for w in sorted(_EVENT_MONTH_ABBR, key=len, reverse=True)]
    )
    + ")"
)
#: a day of the month, 1..31 (a leading zero allowed), a whole number token (review n1, D-3279)
_EVENT_DAY = r"(?:0?[1-9]|[12]\d|3[01])(?!\d)"
#: EVENT (typed, closed; E4.1) = Place[ (CC)][,] D[-D] Month[ Year]: 1-3 capitalised words, a 2-3 capital country code
_EVENT_PLACE = rf"{_UP}{_LW}+(?:[ \-]{_UP}{_LW}+){{0,2}}(?: \({_UP}{{2,3}}\))?"

_TYPED_RE: dict[str, str] = {
    # a volume / issue / bare number never has a year's shape: that is a second date (E4)
    "voliss": rf"(?!{_YEAR}(?!\d))\d{{1,4}}(?: ?\(\d{{1,4}}(?:[-–/]\d{{1,4}})?\))?",
    "num": rf"(?!{_YEAR}(?!\d))\d{{1,4}}",
    "pages": _PAGES,
    "pp": rf"{_PPLEAD} ?{_PAGES}",
    "vol": r"(?:[Vv]ol\.|Bd\.|[Тт]\.|Jg\.|t\.) ?\d{1,4}",
    "no": r"(?:[Nn]o\.|№|Nr\.|[Hh]\.|n\.|núm\.|nº|n°) ?\d{1,4}(?:[-–/]\d{1,4})?",
    "volno": r"(?:[Vv]ol\.|[Тт]\.) ?\d{1,4}, (?:[Nn]o\.|№) ?\d{1,4}",
    "url": _URL_LEAD + _URL_BODY,
    "doi": _DOI,
    "isbn": r"ISBN(?:-1[03])?:? ?[\d-]{9,17}[\dXx]",
    "access": r"(?:\((?:accessed|Accessed|дата обращения|consultado|abgerufen am|consulté le)[: ][^()]{1,40}\)|"
    r"\[(?:cited|Accessed|accessed) [^\[\]]{1,40}\])",
    "edition": r"(?:\d{1,2}(?:st|nd|rd|th)? ed\.|\d{1,2}\. Aufl\.|\d{1,2}-е изд\.|\d{1,2}(?:e|ª|a)? éd\.)",
    "pagecount": r"\d{1,5} ?(?:с\.|p\.|pp\.|S\.|页|頁|ص\.)",
    # [S] (a standard) and [P] (a patent) are no entries' codes: such a line is kept by its own type code (K1)
    "typecode": r"\[(?:J|M|C|D|R|N|Z|G|A|K|EB/OL|J/OL|M/OL|DB/OL|CP/DK|C/OL|D/OL|R/OL)\]",
    "in": r"(?:In:|In|in|En:|Em:|Dans:?|В:|В кн\.:|В сб\.:|У:|در:|في:)(?= )",
    "slash": r"//",
    "editor_pre": rf"(?:Hrsg\. von|herausgegeben von|a cura di|edited by|под (?:общ\. )?ред\.) {_EDNAMES}",
    "editor_post": rf"{_EDNAMES} ?{_EDROLE}",
    "editor_van": rf"{_SUR} {_ININD}(?:, {_SUR} {_ININD}){{0,6}}, editors?",
    "editor_ieee": rf"{_EDNAMES}, Eds?\.",
    "resp": rf"(?:{_INIS} ?{_SUR}|{_SUR} {_INIS})(?:, (?:{_INIS} ?{_SUR}|{_SUR} {_INIS})){{0,6}}",
    "internet": r"\[(?:Internet|Электронный ресурс|Online)\]",
    "ja_editor": rf"[{_HAN}]{{2,4}}編",
    # r2.1 (E4.1): the EVENT field and the ISSN (typed where the ISBN stands, and as T2's serial)
    "event": rf"{_EVENT_PLACE},? {_EVENT_DAY}(?: ?[-–] ?{_EVENT_DAY})? {_EVENT_MONTH}(?: {_YEAR})?(?![^\W_])",
    "issn": r"ISSN:? ?\d{4}-\d{3}[\dXx]",
}
_TYPED: dict[str, re.Pattern[str]] = {k: re.compile(v) for k, v in _TYPED_RE.items()}
_EVENT_RE = _TYPED["event"]
_PLACE_RE = re.compile(
    rf"(?:{_UP}{_LW}*\.?(?:[ \-]{_UP}?{_LW}+\.?){{0,2}}|[{_HAN}]{{2,6}}|{_ARW}(?: {_ARW}){{0,2}})(?: ?: ?)"
)
_QUOTES_OPEN = "\"“„«‹'‘「『[("
#: E5.1: a dotted initialism (>= 2 single capitals, each with its stop) ending a text
_INITIALISM_END = re.compile(rf"(?<![^\W_])(?:{_UP}\.){{2,}}$")


def _slot_opens(ch: str) -> bool:
    """A free slot opens with a capital, a quote or title bracket, or a letter of an uncased script (E5)."""
    if ch in _QUOTES_OPEN:
        return True
    return ch.isalpha() and not ch.islower()


_QUOTE_PAIRS = {
    '"': '"',
    "“": "”",
    "„": "“",
    "«": "»",
    "‹": "›",
    "'": "'",
    "‘": "’",
    "「": "」",
    "『": "』",
    "[": "]",
    "(": ")",
}


def _slot_ok(s: str, i: int, e: int, cap: int) -> bool:
    """A slot's content: within its cap, no year (E4: one date field), no URL; a slot that opens with a quote or a
    bracket is exactly the quoted text (it closes with its pair and holds no other)."""
    if not 0 < e - i <= cap or s[e - 1] == " ":
        return False
    body = s[i:e]
    if "://" in body or _YEAR_TOKEN_RE.search(body):
        return False
    close = _QUOTE_PAIRS.get(body[0])
    if close is not None:
        return len(body) > 2 and body.endswith(close) and close not in body[1:-1]
    return True


# --------------------------------------------------------------------------- the field-sequence engine


@dataclass
class _St:
    s: str
    n: int
    at_end: bool
    ran_out: bool = False
    far: int = 0
    far_prop: str = "E1"
    budget: int = PARSE_BUDGET


_Fld = tuple[int, int, str]
_Step = Callable[[_St, int], Iterator[tuple[int, tuple[_Fld, ...]]]]


def _fail(st: _St, i: int, prop: str) -> None:
    if i >= st.far:
        st.far, st.far_prop = i, prop


def _walk(
    steps: Sequence[_Step], k: int, st: _St, i: int, acc: tuple[_Fld, ...]
) -> Iterator[tuple[int, tuple]]:
    st.budget -= 1
    if st.budget < 0:
        return
    if k == len(steps):
        yield i, acc
        return
    for j, f in steps[k](st, i):
        yield from _walk(steps, k + 1, st, j, acc + f)


def _seq(*steps: _Step) -> _Step:
    def step(st: _St, i: int) -> Iterator[tuple[int, tuple]]:
        yield from _walk(steps, 0, st, i, ())

    return step


def _lit(*opts: str, prop: str = "E1") -> _Step:
    """A delimiter (one of ``opts``, longest first). The remaining text being a proper prefix of one = ran out."""
    opts = tuple(sorted(opts, key=len, reverse=True))

    def step(st: _St, i: int) -> Iterator[tuple[int, tuple]]:
        hit = False
        for o in opts:
            if st.s.startswith(o, i):
                hit = True
                yield i + len(o), ()
        if not hit:
            rest = st.s[i:]
            if any(o.startswith(rest) for o in opts):
                st.ran_out = True
            _fail(st, i, prop)

    return step


def _typed(kind: str, role: str = "typed", prop: str = "E1") -> _Step:
    """A typed field of a closed shape (or the date with ``role='date'``)."""
    rx = _TYPED[kind] if kind in _TYPED else re.compile(kind)

    def step(st: _St, i: int) -> Iterator[tuple[int, tuple]]:
        if i >= st.n:
            st.ran_out = True
            return
        m = rx.match(st.s, i)
        if m and m.end() > i:
            yield m.end(), ((i, m.end(), role),)
        else:
            _fail(st, i, prop)

    return step


def _date(pat: str) -> _Step:
    return _typed(pat, role="date", prop="E4")


def _initialism_stop(s: str, i: int, c: int) -> bool:
    """E5.1: the stop at ``c`` ends a dotted initialism ('P.X.') of the slot opened at ``i``, and a space and a digit or
    a lower-case letter follow it."""
    return (
        s[c] == "."
        and c + 2 < len(s)
        and s[c + 1] == " "
        and (s[c + 2].isdigit() or s[c + 2].islower())
        and _INITIALISM_END.search(s, i, c + 1) is not None
    )


def _slot(role: str, closer: str, cap: int, opens_prop: str = "E5") -> _Step:
    """A free slot: it opens like a slot, runs to the first match of ``closer`` (not consumed), holds no year and no
    URL; with no closer it is OPEN (ran out), or closed by the candidate's end when that is reached (E5). E5.1: in the
    TITLE, where that first stop ends a dotted initialism before a digit or a lower-case letter, the slot may ALSO run
    on to its next closer (the reading closed there is tried first, so none is lost)."""
    rx = re.compile(closer)

    def step(st: _St, i: int) -> Iterator[tuple[int, tuple]]:
        if i >= st.n:
            st.ran_out = True
            return
        if not _slot_opens(st.s[i]):
            _fail(st, i, opens_prop)
            return
        m = rx.search(st.s, i + 1)
        if m is None:
            if _slot_ok(st.s, i, st.n, cap):
                if st.at_end:
                    yield st.n, ((i, st.n, role),)
                else:
                    st.ran_out = True
            _fail(st, st.n, "E5")
            return
        c = m.start()
        if _slot_ok(st.s, i, c, cap):
            yield c, ((i, c, role),)
        else:
            _fail(st, i, "E5")
        while role == "title" and _initialism_stop(st.s, i, c):
            m = rx.search(st.s, c + 1)
            if m is None:
                if _slot_ok(st.s, i, st.n, cap):
                    if st.at_end:
                        yield st.n, ((i, st.n, role),)
                    else:
                        st.ran_out = True
                return
            c = m.start()
            if _slot_ok(st.s, i, c, cap):
                yield c, ((i, c, role),)

    return step


def _cont_year(closer: str) -> _Step:
    """E4.1: a container that may END in the entry's own year (' 2015'), only where an EVENT field follows it; the
    year itself is checked against the date field after the parse (:func:`_years_tied`). With no closer it is open
    until the candidate's end."""
    rx = re.compile(closer)
    yr = re.compile(rf" {_YEAR}$")

    def step(st: _St, i: int) -> Iterator[tuple[int, tuple]]:
        if i >= st.n:
            st.ran_out = True
            return
        if not _slot_opens(st.s[i]):
            _fail(st, i, "E5")
            return
        m = rx.search(st.s, i + 1)
        if m is None:
            st.ran_out = not st.at_end
            _fail(st, st.n, "E5")
            return
        c = m.start()
        y = yr.search(st.s, i, c)
        if _slot_ok(st.s, i, y.start() if y else c, 200):
            yield c, ((i, c, "container"),)
        else:
            _fail(st, i, "E5")

    return step


def _imp(closer: str) -> _Step:
    """The imprint pair 'Place: Publisher' (typed by its structure, free in content; O2): a place in a closed shape,
    ':' and a publisher that opens like a slot, holds no ':', '/', year or URL, up to ``closer``. J2.2 (r2.1): with no
    closer the pair ends at the candidate's text end -- a LEGAL END at a line end in every style, as interpretation
    (e) has it for every other typed field (no later line joins it)."""
    rx = re.compile(closer)

    def step(st: _St, i: int) -> Iterator[tuple[int, tuple]]:
        if i >= st.n:
            st.ran_out = True
            return
        m = _PLACE_RE.match(st.s, i)
        if not m or ":" not in st.s[i : m.end()]:
            _fail(st, i, "E1")
            return
        p = m.end()
        if p >= st.n:
            st.ran_out = True
            return
        if not _slot_opens(st.s[p]):
            _fail(st, p, "E5")
            return
        c = rx.search(st.s, p + 1)
        e = c.start() if c else st.n
        body = st.s[p:e]
        if ":" in body or "/" in body or not _slot_ok(st.s, p, e, 80):
            _fail(st, p, "E5")
            return
        yield e, ((i, e, "typed"),)

    return step


def _opt(*steps: _Step) -> _Step:
    inner = _seq(*steps)

    def step(st: _St, i: int) -> Iterator[tuple[int, tuple]]:
        yield from inner(st, i)
        yield i, ()

    return step


def _alt(*alts: Sequence[_Step]) -> _Step:
    seqs = [_seq(*a) for a in alts]

    def step(st: _St, i: int) -> Iterator[tuple[int, tuple]]:
        for sq in seqs:
            yield from sq(st, i)

    return step


def _stop(opt: bool = False) -> _Step:
    """The closing full stop. ``opt``: it may be absent (after a typed field or the date: a closed shape ends the
    entry); at the candidate's end it may be absent after a free slot too (E5)."""

    def step(st: _St, i: int) -> Iterator[tuple[int, tuple]]:
        if i < st.n and st.s[i] == ".":
            yield i + 1, ()
        if opt or (st.at_end and i == st.n):
            yield i, ()
        elif i == st.n:
            st.ran_out = True

    return step


def _end(st: _St, i: int) -> Iterator[tuple[int, tuple]]:
    if i == st.n:
        yield i, ()
    elif i > st.far:
        _fail(st, i, "E1")


def _head_dot(st: _St, i: int) -> Iterator[tuple[int, tuple]]:
    """The head's closing '. ' (E3), or ' ' when the head already ends in a full stop (an initial or 'et al.')."""
    if st.s.startswith(". ", i):
        yield i + 2, ()
    elif i > 0 and st.s[i - 1] == "." and st.s.startswith(" ", i):
        yield i + 1, ()
    elif st.s[i:] in (".", "") or (i > 0 and st.s[i - 1] == "." and i == st.n):
        st.ran_out = True
    else:
        _fail(st, i, "E3")


# shorthands
_C = (", ", "، ")  # a comma delimiter (Arabic comma in fa / ar)
_TITLE_END = r"[.?!](?: |$)"
_STOP_END = r"\.(?: |$)"


def _title(closer: str = _TITLE_END, opens_prop: str = "E5") -> _Step:
    return _slot("title", closer, 300, opens_prop)


def _cont(closer: str) -> _Step:
    return _slot("container", closer, 200)


def _publ(closer: str) -> _Step:
    return _slot("publisher", closer, 120)


_URLDOI = _alt([_typed("doi")], [_typed("url")])


@dataclass(frozen=True)
class Form:
    """One style's field sequence (after the head): its family, its style signature (R1), whether its head runs into
    the title with no delimiter (E3) and whether such a form may be joined (E3.1), and its steps."""

    name: str
    head: str
    sig: tuple[bool, str, str]
    steps: tuple[_Step, ...]
    nodelim: bool = False
    #: E3.1 (r2.1): a no-delimiter form that may be JOINED over lines like a delimited one (the bracketed date)
    joins: bool = False


def _event_tails() -> list[Sequence[_Step]]:
    """E4.1's two tails after 'Title. ' (the APA forms and the Harvard no-delimiter form): T1 '[In ]Container[ Y],
    EVENT.' and T2 'EVENT. [pages, ]Publisher. SERIAL' (SERIAL = ISSN | ISBN | DOI | URL, required)."""
    return [
        [
            _opt(_typed("in"), _lit(" ")),
            _cont_year(r", "),
            _lit(", "),
            _typed("event"),
            _stop(True),
        ],
        [
            _typed("event"),
            _lit(". "),
            _opt(_typed("pp"), _lit(", ")),
            _publ(_STOP_END),
            _stop(),
            _lit(" "),
            _alt(
                [_typed("issn"), _stop(True)],
                [_typed("isbn"), _stop(True)],
                [_typed("doi")],
                [_typed("url")],
            ),
        ],
    ]


def _apa_body(comma: tuple[str, ...]) -> list[Sequence[_Step]]:
    """APA (and Persian / Arabic: the Arabic comma) after the title's closing '. ' (E5 slots, typed fields)."""
    cc = "[" + "".join(c[0] for c in comma) + "]"
    return [
        *_event_tails(),
        # article: Container, vol(issue), pages. [DOI]
        [
            _cont(rf"{cc} (?=\d)"),
            _lit(*comma),
            _typed("voliss"),
            _opt(_lit(*comma), _typed("pages")),
            _stop(True),
            _opt(_lit(" "), _URLDOI),
        ],
        # 'In' + [editors (Eds.),] container [(pp.)]. Place: Publisher | Publisher.
        [
            _typed("in"),
            _lit(" "),
            _opt(_alt([_typed("editor_post")], [_typed("editor_pre")]), _lit(*comma)),
            _cont(r" \(|\.(?: |$)"),
            _opt(_lit(" ("), _typed("pp"), _lit(")")),
            _lit(". "),
            _alt([_imp(_STOP_END), _stop(True)], [_publ(_STOP_END), _stop()]),
            _opt(_lit(" "), _URLDOI),
        ],
        # In: Container vol (issue), pages.
        [
            _typed("in"),
            _lit(" "),
            _cont(r" (?=\d)"),
            _lit(" "),
            _typed("voliss"),
            _lit(*comma),
            _typed("pp"),
            _stop(True),
        ],
        # editors. Place: Publisher[, pages].
        [
            _typed("editor_pre"),
            _lit(". "),
            _imp(r"\.(?: |$)|, "),
            _opt(_lit(*comma), _typed("pp")),
            _stop(True),
        ],
        # Place: Publisher. [URL | ISBN | ISSN]
        [
            _imp(_STOP_END),
            _stop(True),
            _opt(
                _lit(" "),
                _alt(
                    [_typed("doi")],
                    [_typed("url")],
                    [_typed("isbn")],
                    [_typed("issn"), _stop(True)],
                ),
            ),
        ],
        # Publisher. [URL]
        [_publ(_STOP_END), _stop(), _opt(_lit(" "), _URLDOI)],
        # URL / DOI straight after the title (a web document with no site name)
        [_URLDOI],
    ]


def _apa_comma_body() -> list[Sequence[_Step]]:
    """The comma variant ('Surname I. (2015), Title, ...'): fields separated by ', '."""
    return [
        [_typed("editor_pre"), _lit(", "), _imp(_STOP_END), _stop(True)],
        [_imp(_STOP_END), _stop(True)],
        [
            _cont(r", (?=\d|pp?\.)"),
            _lit(", "),
            _alt([_typed("pp")], [_typed("num")]),
            _opt(_lit(", "), _alt([_typed("pp")], [_typed("num")])),
            _opt(_lit(", "), _typed("pp")),
            _stop(True),
        ],
    ]


def _forms() -> tuple[Form, ...]:
    forms: list[Form] = []
    # --- APA family: Head (Date). Title. ...   | Head (Date): Title. ... | Head (Date), Title, ...
    date_open = _lit(" (", ". (", "(")
    for comma, fam in ((_C, "apa"),):
        forms.append(
            Form(
                "apa",
                fam,
                (True, "head", "."),
                (
                    date_open,
                    _date(_DATE_IN),
                    _lit(")"),
                    _lit(". ", prop="E3"),
                    _title(),
                    _lit(". ", "? ", "! "),
                    _alt(*_apa_body(comma)),
                    _end,
                ),
            )
        )
        forms.append(
            Form(
                "apa_colon",
                fam,
                (True, "head", ":"),
                (
                    date_open,
                    _date(_DATE_IN),
                    _lit(")"),
                    _lit(": ", prop="E3"),
                    _title(),
                    _lit(". ", "? ", "! "),
                    _alt(*_apa_body(comma)),
                    _end,
                ),
            )
        )
    forms.append(
        Form(
            "apa_comma",
            "apa",
            (True, "head", ","),
            (
                _lit(" ("),
                _date(_DATE_IN),
                _lit(")"),
                _lit(", ", prop="E3"),
                _title(r", "),
                _lit(", "),
                _alt(*_apa_comma_body()),
                _end,
            ),
        )
    )
    # --- Chicago author-date: Head. Year. "Title." ... | Head. Year. Title. ...
    q_title = [_lit('"', "“"), _title(r'[.,]?["”]'), _lit('."', ".”", ',"', ",”", '"', "”")]
    chi_ad_q = [
        [
            _cont(r" (?=\d)"),
            _lit(" "),
            _typed("voliss"),
            _lit(": "),
            _typed("pages"),
            _stop(True),
            _opt(_lit(" "), _URLDOI),
        ],
        [
            _typed("in"),
            _lit(" "),
            _cont(r", "),
            _lit(", "),
            _typed("editor_pre"),
            _lit(", "),
            _typed("pages"),
            _lit(". "),
            _imp(_STOP_END),
            _stop(True),
        ],
        [_cont(r"\. "), _lit(". "), _URLDOI],
    ]
    chi_unq = [[_imp(_STOP_END), _stop(True)], [_publ(_STOP_END), _stop()]]
    forms.append(
        Form(
            "chicago_ad",
            "chicago",
            (True, "head", "."),
            (
                _head_dot,
                _date(_DATE_TAIL),
                _lit(". "),
                _alt(
                    [*q_title, _lit(" "), _alt(*chi_ad_q)], [_title(), _lit(". "), _alt(*chi_unq)]
                ),
                _end,
            ),
        )
    )
    # --- Chicago notes-bibliography and MLA: Head. "Title." ... Year ...
    nb_q = [
        # NB article: Container 12, no. 3 (2015): 45-60.
        [
            _cont(r" (?=\d)"),
            _lit(" "),
            _typed("num"),
            _lit(", "),
            _typed("no"),
            _lit(" ("),
            _date(_DATE_TAIL),
            _lit("): "),
            _typed("pages"),
            _stop(True),
        ],
        # NB chapter: In Container, edited by ..., 1-19. Place: Publisher, 2015.
        [
            _typed("in"),
            _lit(" "),
            _cont(r", "),
            _lit(", "),
            _typed("editor_pre"),
            _lit(", "),
            _typed("pages"),
            _lit(". "),
            _imp(r", (?=\d)"),
            _lit(", "),
            _date(_DATE_TAIL),
            _stop(True),
        ],
        # NB web: Site, 2015. URL
        [_cont(r", (?=\d)"), _lit(", "), _date(_DATE_TAIL), _lit(". "), _URLDOI],
        # MLA article: Container, vol. 12, no. 3, 2015, pp. 45-60.
        [
            _cont(r", "),
            _lit(", "),
            _typed("vol"),
            _opt(_lit(", "), _typed("no")),
            _lit(", "),
            _date(_DATE_TAIL),
            _opt(_lit(", "), _typed("pp")),
            _stop(True),
            _opt(_lit(" "), _URLDOI),
        ],
        # MLA chapter: Container, edited by ..., Publisher, 2015, pp. 1-19.
        [
            _cont(r", "),
            _lit(", "),
            _typed("editor_pre"),
            _lit(", "),
            _publ(r", (?=\d)"),
            _lit(", "),
            _date(_DATE_TAIL),
            _lit(", "),
            _typed("pp"),
            _stop(True),
        ],
        # MLA web: Site, 2015, URL
        [_cont(r", (?=\d)"), _lit(", "), _date(_DATE_TAIL), _lit(", "), _URLDOI, _stop(True)],
    ]
    nb_unq = [
        [_imp(r", (?=\d)"), _lit(", "), _date(_DATE_TAIL), _stop(True)],
        [_publ(r", (?=\d)"), _lit(", "), _date(_DATE_TAIL), _stop(True)],
    ]
    forms.append(
        Form(
            "chicago_nb_mla",
            "chicago",
            (True, "tail", "."),
            (
                _head_dot,
                _alt([*q_title, _lit(" "), _alt(*nb_q)], [_title(), _lit(". "), _alt(*nb_unq)]),
                _end,
            ),
        )
    )
    # --- Harvard: Head (Year) 'Title', ...  |  Head (Year) Title. ... (no delimiter: strong, a capital; joined, E3.1)
    h_q = [
        _lit("'", "‘", '"', "“", prop="E3"),
        _title(r"['’\"”],"),
        _lit("',", "’,", '",', "”,"),
        _lit(" "),
    ]
    forms.append(
        Form(
            "harvard_quoted",
            "harvard",
            (True, "head", ""),
            (
                _lit(" ("),
                _date(_DATE_IN),
                _lit(") ", prop="E3"),
                *h_q,
                _alt(
                    [
                        _cont(r", (?=\d)"),
                        _lit(", "),
                        _typed("voliss"),
                        _lit(", "),
                        _typed("pp"),
                        _stop(True),
                        _opt(_lit(" "), _URLDOI),
                    ],
                    [
                        _typed("in"),
                        _lit(" "),
                        _opt(_typed("editor_post"), _lit(" ")),
                        _cont(r"\. "),
                        _lit(". "),
                        _imp(r", (?=pp?\.|S\.)|\.(?: |$)"),
                        _opt(_lit(", "), _typed("pp")),
                        _stop(True),
                    ],
                ),
                _end,
            ),
        )
    )
    forms.append(
        Form(
            "harvard_nodelim",
            "harvard",
            (True, "head", ""),
            (
                _lit(" ("),
                _date(_DATE_IN),
                _lit(") ", prop="E3"),
                _title(r"\. ", opens_prop="E3"),
                _lit(". "),
                _alt(
                    *_event_tails(),
                    [_imp(_STOP_END), _stop(True)],
                    [_publ(_STOP_END), _stop()],
                    [
                        _typed(r"(?:Available at|URL|Retrieved from): ?" + _URL_BODY),
                        _opt(_lit(" "), _typed("access")),
                        _stop(True),
                    ],
                    [
                        _cont(r" (?=\d)"),
                        _lit(" "),
                        _typed("num"),
                        _lit(":"),
                        _typed("pages"),
                        _stop(True),
                    ],
                ),
                _end,
            ),
            nodelim=True,
            joins=True,
        )
    )
    # --- Vancouver: Head. Title. Container. 2015;12(3):45-60.
    forms.append(
        Form(
            "vancouver",
            "vancouver",
            (True, "tail", "."),
            (
                _head_dot,
                _title(r"[.?!](?: |$)| \["),
                _alt(
                    [
                        _lit(". "),
                        _cont(r"\. (?=\d|[A-Z][a-z]{2} )"),
                        _lit(". "),
                        _date(_DATE_TAIL),
                        _lit(";"),
                        _typed("voliss"),
                        _lit(":"),
                        _typed("pages"),
                        _stop(True),
                    ],
                    [
                        _lit(". "),
                        _alt([_imp(r"; ")], [_publ(r"; ")]),
                        _lit("; "),
                        _date(_DATE_TAIL),
                        _stop(True),
                    ],
                    [
                        _lit(". "),
                        _typed("in"),
                        _lit(" "),
                        _typed("editor_van"),
                        _lit(". "),
                        _cont(r"\. "),
                        _lit(". "),
                        _imp(r"; "),
                        _lit("; "),
                        _date(_DATE_TAIL),
                        _lit(". "),
                        _typed("pp"),
                        _stop(True),
                    ],
                    [
                        _lit(" "),
                        _typed("internet"),
                        _lit(". "),
                        _imp(r"; "),
                        _lit("; "),
                        _date(_DATE_TAIL),
                        _opt(_lit(" "), _typed("access")),
                        _lit(". "),
                        _typed("url"),
                    ],
                ),
                _end,
            ),
        )
    )
    # --- IEEE: Head, "Title," Container, vol., no., pp., Year.  |  Head, Title. Place: Publisher, Year.
    ieee_chain_item = _alt(
        [_typed("volno")],
        [_typed("vol")],
        [_typed("no")],
        [_typed("pp")],
        [_typed("editor_ieee")],
        [_imp(r", ")],
    )
    forms.append(
        Form(
            "ieee",
            "ieee",
            (False, "tail", ","),
            (
                _lit(", ", prop="E3"),
                _alt(
                    [
                        _lit('"', "“"),
                        _title(r',["”]'),
                        _lit(',"', ",”"),
                        _lit(" "),
                        _alt(
                            [
                                _opt(_typed("in"), _lit(" ")),
                                _cont(r", "),
                                _opt(_lit(", "), ieee_chain_item),
                                _opt(_lit(", "), ieee_chain_item),
                                _opt(_lit(", "), ieee_chain_item),
                                _lit(", "),
                                _date(_DATE_TAIL),
                                _opt(_lit(", "), _alt([_typed("pp")], [_typed("no")])),
                                _stop(True),
                                _opt(_lit(" "), _URLDOI),
                            ],
                            [
                                _cont(r", (?=[A-Z0-9])"),
                                _lit(", "),
                                _date(_DATE_TAIL),
                                _lit(". "),
                                _typed("url"),
                            ],
                        ),
                    ],
                    [
                        _title(r"[.?!] |, (?=\d)"),
                        _opt(_lit(", "), _typed("edition")),
                        _lit(". "),
                        _alt(
                            [_imp(r", (?=[A-Z]?[a-z.]* ?\d)")], [_publ(r", (?=[A-Z]?[a-z.]* ?\d)")]
                        ),
                        _lit(", "),
                        _date(_DATE_TAIL),
                        _stop(True),
                    ],
                ),
                _end,
            ),
        )
    )
    # --- GOST 7.1 / R 7.0.5: Head Title // Container. — 2015. — № 3. — С. 45–60.  (no delimiter: one line, strong)
    dash = (". — ", ". – ", ". ")
    gost_item = _alt(
        [_typed("volno")],
        [_typed("vol")],
        [_typed("no")],
        [_typed("pp")],
        [_typed("pagecount")],
        [_typed("url")],
        [_typed("doi")],
    )
    forms.append(
        Form(
            "gost",
            "gost",
            (True, "tail", ""),
            (
                _lit(" ", prop="E3"),
                _title(r" // | / |\. [—–] |\. |\.$| \[", opens_prop="E3"),
                _opt(_lit(" / "), _typed("resp")),
                _alt(
                    [
                        _lit(" "),
                        _typed("slash"),
                        _lit(" "),
                        _cont(r"\. [—–] |\. | / "),
                        _alt(
                            [
                                _lit(*dash),
                                _date(_DATE_TAIL),
                                _opt(_lit(*dash), gost_item),
                                _opt(_lit(*dash), gost_item),
                                _opt(_lit(*dash), gost_item),
                            ],
                            [
                                _opt(_lit(" / "), _typed("editor_pre")),
                                _lit(*dash),
                                _imp(r", (?=\d)"),
                                _lit(", "),
                                _date(_DATE_TAIL),
                                _opt(_lit(*dash), gost_item),
                            ],
                        ),
                        _stop(True),
                    ],
                    [
                        _lit(*dash),
                        _opt(_typed("edition"), _lit(*dash)),
                        _alt([_imp(r", (?=\d)")], [_publ(r", (?=\d)")]),
                        _lit(", "),
                        _date(_DATE_TAIL),
                        _opt(_lit(*dash), _typed("pagecount")),
                        _stop(True),
                    ],
                    [
                        _opt(_lit(" "), _typed("internet")),
                        _lit(*dash),
                        _date(_DATE_TAIL),
                        _lit(*dash),
                        _typed("url"),
                        _opt(_lit(" "), _typed("access")),
                        _stop(True),
                    ],
                ),
                _end,
            ),
            nodelim=True,
        )
    )
    # --- GB/T 7714 numeric: Head. Title[J]. Container, 2015, 12(3): 45-60.
    dot = (". ", ".")
    cm = (", ", ",")
    co = (": ", ":")
    gbt_title = _title(r"\[|\. ?|\.$|//")
    forms.append(
        Form(
            "gbt_num",
            "gbt",
            (True, "tail", "."),
            (
                _alt([_head_dot], [_lit(".")]),
                gbt_title,
                _alt(
                    [
                        _opt(_typed("typecode")),
                        _lit(*dot),
                        _cont(r", ?(?=\d)"),
                        _lit(*cm),
                        _date(_DATE_TAIL),
                        _opt(_lit(*cm), _typed("voliss")),
                        _opt(_lit(*co), _typed("pages")),
                        _stop(True),
                    ],
                    [
                        _opt(_typed("typecode")),
                        _lit(*dot),
                        _opt(_typed("edition"), _lit(*dot)),
                        _alt([_imp(r", ?(?=\d)")], [_publ(r", ?(?=\d)")]),
                        _lit(*cm),
                        _date(_DATE_TAIL),
                        _opt(_lit(*co), _typed("pages")),
                        _stop(True),
                    ],
                    [
                        _opt(_typed("typecode")),
                        _typed("slash"),
                        _cont(r"\. ?"),
                        _lit(*dot),
                        _imp(r", ?(?=\d)"),
                        _lit(*cm),
                        _date(_DATE_TAIL),
                        _lit(*co),
                        _typed("pages"),
                        _stop(True),
                    ],
                    [
                        # an electronic resource carries its type code ([EB/OL]) before the URL
                        _typed("typecode"),
                        _lit(*dot),
                        _cont(r", ?(?=\d)"),
                        _lit(*cm),
                        _date(_DATE_TAIL),
                        _lit(*dot),
                        _typed("url"),
                        _stop(True),
                    ],
                ),
                _end,
            ),
        )
    )
    forms.append(
        Form(
            "gbt_ay",
            "gbt",
            (True, "head", "."),
            (
                _lit(*cm),
                _date(_DATE_TAIL),
                _lit(*dot),
                gbt_title,
                _alt(
                    [
                        _opt(_typed("typecode")),
                        _lit(*dot),
                        _cont(r", ?(?=\d)"),
                        _lit(*cm),
                        _typed("voliss"),
                        _lit(*co),
                        _typed("pages"),
                        _stop(True),
                    ],
                    [
                        _opt(_typed("typecode")),
                        _lit(*dot),
                        # J2.2: the closing stop may be absent after the imprint pair (a typed field), not after a slot
                        _alt(
                            [_imp(r"\.(?: |$)|\.$"), _stop(True)],
                            [_publ(r"\.(?: |$)|\.$"), _stop()],
                        ),
                    ],
                    [
                        _opt(_typed("typecode")),
                        _typed("slash"),
                        _cont(r"\. ?"),
                        _lit(*dot),
                        _imp(r": ?(?=\d)"),
                        _lit(*co),
                        _typed("pages"),
                        _stop(True),
                    ],
                    [
                        _typed("typecode"),
                        _lit(*dot),
                        _cont(r"\. ?"),
                        _lit(*dot),
                        _typed("url"),
                        _stop(True),
                    ],
                ),
                _end,
            ),
        )
    )
    # --- Japanese: Head (2015)「Title」『Container』7(1), 1-19.  |  Head (2015)『Title』Publisher.
    forms.append(
        Form(
            "japanese",
            "ja",
            (True, "head", ""),
            (
                _lit(" (", "("),
                _date(_DATE_IN),
                _lit(")"),
                _alt(
                    [
                        _lit("「"),
                        _title(r"」"),
                        _lit("」"),
                        _alt(
                            [
                                _lit("『"),
                                _cont(r"』"),
                                _lit("』"),
                                _typed("voliss"),
                                _opt(_lit(", ", ","), _typed("pages")),
                                _stop(True),
                            ],
                            [
                                _typed("ja_editor"),
                                _lit("『"),
                                _cont(r"』"),
                                _lit("』"),
                                _publ(r", ?(?=\d)"),
                                _lit(", ", ","),
                                _typed("pages"),
                                _stop(True),
                            ],
                        ),
                    ],
                    [
                        _lit("『"),
                        _title(r"』"),
                        _lit("』"),
                        _alt([_imp(_STOP_END), _stop(True)], [_publ(_STOP_END), _stop()]),
                    ],
                ),
                _end,
            ),
        )
    )
    return tuple(forms)


FORMS: tuple[Form, ...] = _forms()


# --------------------------------------------------------------------------- one candidate


_MARKER_RE = re.compile(r"^\s*(?:\[\d{1,4}\]|\(\d{1,3}\)|\d{1,3}[.)](?!\d))\s*")
#: A bullet (or a footnote back-arrow) before an entry: stripped before the shapes are read, never a marker itself.
_BULLET_RE = re.compile(r"^\s*(?:[-–—•*▪◦·]|↑|\^)(?:\s*↑)?\s+")

#: A line led by a standard's designation: never a candidate (an early veto no property relies on; K1).
_STANDARD_RE = re.compile(
    r"^(?:ГОСТ|GOST|ОСТ|СТО|СНиП|СП|СанПиН|ТУ|РД|ПБ|ISO|IEC|ISO/IEC|EN|DIN|VDI|VDE|BS|ASTM|ANSI|ASME|API|IEEE|NFPA|"
    r"UL|JIS|KS|GB|GB/T|GB/Z|JB|JB/T|HG|SH|DL|NB|YY|NF|UNE|UNI|ÖNORM|SN|SS|AS|CSA|ITU-T|ETSI|МЭК|ИСО|DSTU|ДСТУ|"
    r"ISIRI|IS)\b[\s/-]?(?:[A-ZА-Яa-z]{1,4}[\s/-]?){0,2}\s?\d"
)
#: A line led by a legal act's title: never a candidate either (K1: the only keeper of an act under a short Han
#: corporate author is this list, for the leads it names).
_LEGAL_RE = re.compile(
    _MARKS_RE.sub(
        "",
        r"^(?:Федеральн\w* закон|Закон|Постановлени\w+|Приказ|Распоряжени\w+|Указ|Кодекс|Регламент|"
        r"Regulation \(|Directive \d|Council Directive|Commission (?:Regulation|Directive|Decision)|"
        r"Real Decreto|Decreto|Ley \d|Reglamento \(|Gesetz|Verordnung|Richtlinie \d|"
        r"Loi n|Décret|Arrêté|"
        r"قانون|آیین‌نامه|آیین نامه|مصوبه|"
        r"中华人民共和国|国务院)",
    )
)


def _body_start(s: str) -> int:
    """The offset where a candidate's head may start: after an optional bullet and list marker."""
    p = 0
    b = _BULLET_RE.match(s)
    if b:
        p = b.end()
    m = _MARKER_RE.match(s, p)
    if m:
        p = m.end()
    return p


def _led_by_designation(view: str) -> bool:
    """A (viewed) line led by a standard's designation or a legal act's title (K1: never a candidate and never joined
    to one; for an act under a short Han corporate author the only keeper)."""
    p = _body_start(view)
    return bool(_STANDARD_RE.match(view[p:]) or _LEGAL_RE.match(view[p:]))


def protected(line: str) -> bool:
    """A line led by a standard's designation or a legal act's title (folded): never a candidate."""
    s = fold_line(line)
    body = s[_body_start(s) :]
    return bool(_STANDARD_RE.match(body) or _LEGAL_RE.match(body))


def _heads_at(s: str, p: int) -> dict[str, int]:
    """The head (E2) of each family that opens ``s`` at ``p``: family -> head end."""
    out: dict[str, int] = {}
    for fam, rx in _HEADS.items():
        m = rx.match(s, p)
        if not m:
            continue
        if fam in ("gbt", "ja") and m.group(0)[:1] and "\u3400" <= m.group(0)[0] <= "\u9fff":
            if not _HAN_HEAD_END.match(s, m.end()):
                continue
        elif not m.group(0).endswith((".", "]")) and not _HEAD_FOLLOW.match(s, m.end()):
            continue  # a name list running on into words is no closed head (E2 / E3)
        out[fam] = m.end()
    return out


def opens_head(line_view: str) -> bool:
    """E2 at the start of a (viewed) line: after an optional bullet and marker, a head in a closed shape."""
    p = _body_start(line_view)
    if _STANDARD_RE.match(line_view[p:]) or _LEGAL_RE.match(line_view[p:]):
        return False
    return bool(_heads_at(line_view, p))


@dataclass
class Parse:
    """What one candidate's text reads as: ``tier`` ('strong' | 'weak' | '' = not an entry), its form's signature,
    its fields (view offsets: start, end, role), whether the text ran out mid-sequence (unfinished), and the first
    property that failed (census)."""

    tier: str = ""
    sig: tuple = ()
    form: str = ""
    fields: tuple[_Fld, ...] = ()
    unfinished: bool = False
    failed: str = "E2"
    nodelim: bool = False


def _tier(fields: Sequence[_Fld]) -> str:
    roles = [r for _s, _e, r in fields]
    if "title" not in roles or "date" not in roles or "author" not in roles:
        return ""
    after = roles[roles.index("title") + 1 :]
    if "typed" in after:
        return "strong"
    if "container" in after or "publisher" in after:
        return "weak"
    return ""


_RANK = {"": 0, "weak": 1, "strong": 2}


def _years_tied(s: str, fields: Sequence[_Fld]) -> bool:
    """E4.1: outside the date field the entry's OWN year stands only as a container's last token before an EVENT
    (:func:`_cont_year`) and inside the EVENT; each such year equals the date field's year (folded), and a reading
    with an EVENT holds at least one (T1 with no year in its tail and T2 without the event's year are not entries)."""
    dy = None
    for a, b, r in fields:
        if r == "date":
            m = _YEAR_TOKEN_RE.search(s, a, b)
            dy = m.group(0) if m else None
    has_event = tied = False
    for a, b, r in fields:
        event = r == "typed" and _EVENT_RE.fullmatch(s, a, b) is not None
        has_event = has_event or event
        if r == "container" or event:
            for m in _YEAR_TOKEN_RE.finditer(s, a, b):
                if m.group(0) != dy:
                    return False
                tied = True
    return tied or not has_event


def parse_candidate(s: str, *, single_line: bool, at_end: bool) -> Parse:
    """Read ``s`` (a viewed candidate text) by every style's field sequence (E1-E6). The best complete reading wins
    (strong over weak); a no-delimiter form counts only strong, with a capitalised title, and on one line unless the
    form may be joined (E3, E3.1). A complete no-delimiter reading CLOSES the candidate at either tier (J2.1): it is
    then no longer unfinished, so it joins no further line."""
    out = Parse()
    if len(s) > MAX_ENTRY_CHARS:
        out.failed = "E1"
        return out
    p = _body_start(s)
    if _STANDARD_RE.match(s[p:]) or _LEGAL_RE.match(s[p:]):
        return out
    heads = _heads_at(s, p)
    if not heads:
        return out
    out.failed = "E3"
    budget = PARSE_BUDGET
    far = -1
    closed = False
    for form in FORMS:
        he = heads.get(form.head)
        if he is None:
            continue
        st = _St(s, len(s), at_end, budget=budget)
        for _j, flds in _walk(form.steps, 0, st, he, ((p, he, "author"),)):
            t = _tier(flds)
            if t and not _years_tied(s, flds):
                if st.far <= len(s):
                    st.far, st.far_prop = len(s), "E4"
                continue
            if form.nodelim and t:
                closed = True
                ti = next(a for a, _b, r in flds if r == "title")
                if (
                    (not single_line and not form.joins)
                    or t != "strong"
                    or not (s[ti].isupper() or s[ti] in _QUOTES_OPEN)
                ):
                    if st.far <= ti:
                        st.far, st.far_prop = ti, "E3"
                    t = ""
            if not t:
                if st.far < len(s):
                    st.far, st.far_prop = len(s), "E6"
                continue
            if _RANK[t] > _RANK[out.tier]:
                out.tier, out.sig, out.form, out.fields, out.nodelim = (
                    t,
                    form.sig,
                    form.name,
                    flds,
                    form.nodelim,
                )
        budget = max(st.budget, 0)
        if st.ran_out and (not form.nodelim or form.joins):
            out.unfinished = True
        if st.far > far:
            far, out.failed = st.far, st.far_prop
        if out.tier == "strong" or budget <= 0:
            break
    if out.tier or closed:
        out.unfinished = False
    return out


# --------------------------------------------------------------------------- the document


@dataclass(frozen=True)
class DocChunk:
    """What the detector reads of a chunk: its canon offset and text, its section path; id and language for the
    relation locate."""

    chunk_id: str
    seq: int
    kind: str
    char_start: int
    char_end: int
    text: str
    section_path: str | None = None
    language: str = "und"


@dataclass(frozen=True)
class Entry:
    """A dropped entry: its FIELD HULL [start, end) in canon offsets (first field start to its last character; a
    bullet and a list marker outside), and what the census reads of it (counts only)."""

    start: int
    end: int
    tier: str = "strong"
    sig: tuple = ()
    lines: int = 1
    script: str = "other"
    #: (canon start, canon end, role) of every field
    fields: tuple[tuple[int, int, str], ...] = ()


@dataclass(frozen=True)
class Run:
    arm: str
    entries: tuple[Entry, ...]

    @property
    def start(self) -> int:
        return self.entries[0].start

    @property
    def end(self) -> int:
        return self.entries[-1].end


@dataclass
class Runs:
    """The document's dropped entries by arm, with an _opt(log n) membership test, and the detector's census of the
    document (entries read and near-entries kept, by kind; counts only)."""

    runs: list[Run] = field(default_factory=list)
    census: dict[str, Counter] = field(default_factory=dict)

    def __post_init__(self) -> None:
        spans = sorted((e.start, e.end, r.arm, e) for r in self.runs for e in r.entries)
        self._starts = [s for s, _e, _a, _x in spans]
        self._spans = spans

    @property
    def entry_count(self) -> int:
        return len(self._spans)

    def entry_of(self, start: int, end: int) -> tuple[str, Entry] | None:
        """(arm, entry) of the dropped entry whose hull CONTAINS ``[start, end)``, else None."""
        i = bisect.bisect_right(self._starts, start) - 1
        if i < 0:
            return None
        s, e, arm, entry = self._spans[i]
        return (arm, entry) if s <= start and end <= e else None

    def arm_of(self, start: int, end: int) -> str | None:
        """The arm of the dropped entry that CONTAINS ``[start, end)``, else None."""
        hit = self.entry_of(start, end)
        return hit[0] if hit else None


def canon_view(chunks: Iterable[DocChunk]) -> tuple[int, str]:
    """``(base, buffer)``: the document's canon over its text / table chunks, ``buffer[i]`` = canon ``base + i``. A
    chunk whose text is not its canon slice is skipped; overlaps are joined once; a gap reads as line breaks."""
    pieces: list[str] = []
    base: int | None = None
    pos = 0
    for ch in sorted(chunks, key=lambda c: (c.char_start, c.seq)):
        if ch.kind not in ("text", "table") or len(ch.text) != ch.char_end - ch.char_start:
            continue
        if base is None:
            base = pos = ch.char_start
        if ch.char_start > pos:
            pieces.append("\n" * (ch.char_start - pos))
            pos = ch.char_start
        if ch.char_end > pos:
            pieces.append(ch.text[pos - ch.char_start :])
            pos = ch.char_end
    return (base or 0), "".join(pieces)


_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
_FIGURE_TOKEN_RE = re.compile(r"^\s*(?:\[\[[A-Z][A-Z-]*\b.*\]\]|<!--.*-->)\s*$")
_PAGE_NUMBER_RE = re.compile(
    r"^\s*[-–—]?\s*\d{1,4}\s*[-–—]?\s*$|"
    r"^\s*(?:page|p\.|стр\.|с\.|seite|página|pagina)\s*\d{1,4}(?:\s*(?:of|из|/)\s*\d{1,4})?\s*$",
    re.IGNORECASE,
)
_TOC_RE = re.compile(r"(?:\.{2,}|…+|(?:\s\.){2,})\s*\d{1,4}\s*$")


@dataclass
class _Line:
    start: int
    end: int
    folded: str
    cls: str  # blank | furniture | toc | ref_heading | heading | content


def _classify(lines: list[tuple[int, int, str]]) -> list[_Line]:
    out: list[_Line] = []
    prev_open = True  # the previous line is blank / furniture / start
    for s, e, raw in lines:
        if not raw.strip():
            out.append(_Line(s, e, "", "blank"))
            prev_open = True
            continue
        if _FENCE_RE.match(raw) or _TABLE_SEP_RE.match(raw) or _FIGURE_TOKEN_RE.match(raw):
            out.append(_Line(s, e, "", "furniture"))
            prev_open = True
            continue
        if len(raw) > MAX_LINE_CHARS:
            out.append(_Line(s, e, "", "content"))
            prev_open = False
            continue
        folded = fold_line(raw)
        if _PAGE_NUMBER_RE.match(folded):
            out.append(_Line(s, e, folded, "furniture"))
            prev_open = True
            continue
        if _TOC_RE.search(folded[-80:]):
            out.append(_Line(s, e, folded, "toc"))
            prev_open = False
            continue
        md = bool(_MD_HEADING_RE.match(raw))
        if (md or prev_open) and is_reference_heading(raw):
            out.append(_Line(s, e, folded, "ref_heading"))
            prev_open = True
            continue
        if md:
            out.append(_Line(s, e, folded, "heading"))
            prev_open = True
            continue
        out.append(_Line(s, e, folded, "content"))
        prev_open = False
    return out


@dataclass
class _Item:
    """One unit R1 counts: an entry (its hull, tier, signature, fields) or a non-entry line, or a break."""

    kind: str  # entry | other | break | ref_heading
    start: int = 0
    end: int = 0
    tier: str = ""
    sig: tuple = ()
    lines: int = 1
    script: str = "other"
    fields: tuple[tuple[int, int, str], ...] = ()
    headed: bool = False
    section: str | None = None
    #: the item starts inside a chunk whose section-path leaf is a reference heading
    ref_section: bool = False


def _script(ch: str) -> str:
    o = ord(ch)
    if o < 0x250:
        return "latin"
    if 0x400 <= o < 0x530:
        return "cyrillic"
    if 0x600 <= o < 0x700 or 0xFB50 <= o < 0xFF00:
        return "arabic"
    if 0x3040 <= o < 0xA000:
        return "cjk"
    return "other"


def _hull(raw: str, raw_base: int, a: int, b: int) -> tuple[int, int]:
    """Canon [start, end) from raw offsets [a, b): widened over invisible marks that touch it (a claim's cited span
    may start or end on one)."""
    while a > 0 and _MARKS_RE.match(raw[a - 1]):
        a -= 1
    while b < len(raw) and _MARKS_RE.match(raw[b]):
        b += 1
    return raw_base + a, raw_base + b


def _line_units(
    buffer: str, base: int, lines: list[_Line], census: dict[str, Counter]
) -> list[_Item]:
    """J1-J3 over the classified lines: the item stream R1 counts."""
    items: list[_Item] = []
    views: dict[int, tuple[str, list[int]]] = {}

    def view(k: int) -> tuple[str, list[int]]:
        if k not in views:
            ln = lines[k]
            views[k] = _view(buffer[ln.start - base : ln.end - base])
        return views[k]

    near = census.setdefault("near_entries", Counter())
    k = 0
    while k < len(lines):
        ln = lines[k]
        if ln.cls in ("blank", "furniture"):
            k += 1
            continue
        if ln.cls in ("toc", "heading"):
            items.append(_Item("break", ln.start, ln.end))
            k += 1
            continue
        if ln.cls == "ref_heading":
            items.append(_Item("ref_heading", ln.start, ln.end))
            k += 1
            continue
        s0, _m0 = view(k)
        if not s0 or len(s0) > MAX_LINE_CHARS or not opens_head(s0):
            items.append(_Item("other", ln.start, ln.end))
            k += 1
            continue
        # a candidate opens here (J1)
        cand = [k]
        text, pmap = s0, list(_m0)
        offsets = [(0, k)]  # (view offset where line k's text starts, line index)
        result: Parse | None = None
        while True:
            r = parse_candidate(text, single_line=len(cand) == 1, at_end=False)
            if r.tier:
                result = r if (len(cand) == 1 or r.tier == "strong") else None
                if result is None:
                    near[f"J3|{_script(text[0])}"] += 1
                break
            nxt = cand[-1] + 1
            can_join = (
                r.unfinished
                and len(cand) < MAX_JOIN_LINES
                and nxt < len(lines)
                and lines[nxt].cls == "content"
                and bool(view(nxt)[0])
                and len(view(nxt)[0]) <= MAX_LINE_CHARS
                and not opens_head(view(nxt)[0])
                and not _led_by_designation(view(nxt)[0])
            )
            if can_join:
                s2, m2 = view(nxt)
                offsets.append((len(text) + 1, nxt))
                pmap = pmap + [pmap[-1]] + list(m2)
                text = text + " " + s2
                cand.append(nxt)
                continue
            if r.unfinished:
                # the candidate ends here: its last slot closes at the end (E5)
                r2 = parse_candidate(text, single_line=len(cand) == 1, at_end=True)
                if r2.tier and (len(cand) == 1 or r2.tier == "strong"):
                    result = r2
                    break
                r = r2 if r2.failed else r
            prop = "J3" if len(cand) > 1 else r.failed
            near[f"{prop}|{_script(text[0])}"] += 1
            break
        if result is None:
            for j in cand:
                items.append(_Item("other", lines[j].start, lines[j].end))
            k = cand[-1] + 1
            continue
        # map the fields back to canon offsets
        fields: list[tuple[int, int, str]] = []
        for a, b, role in result.fields:
            ca = _raw_at(offsets, pmap, lines, a)
            cb = _raw_at(offsets, pmap, lines, b - 1) + 1
            fields.append((ca, cb, role))
        first = min(f[0] for f in fields)
        last_v = len(text) - 1
        hull_end = _raw_at(offsets, pmap, lines, last_v) + 1
        hs, he = _hull(buffer, base, first - base, hull_end - base)
        items.append(
            _Item(
                "entry",
                hs,
                he,
                result.tier,
                result.sig,
                len(cand),
                _script(text[result.fields[0][0]]),
                tuple(fields),
            )
        )
        k = cand[-1] + 1
    return items


def _raw_at(offsets: list[tuple[int, int]], pmap: list[int], lines: list[_Line], vi: int) -> int:
    """The canon offset of the candidate's view character ``vi``."""
    li = 0
    for j, (o, _ln) in enumerate(offsets):
        if o <= vi:
            li = j
    return lines[offsets[li][1]].start + pmap[vi]


def _sig_class(sig: tuple) -> tuple:
    """R1.1: the count compares head order and date position; where the date stands at the HEAD, '. ' and no delimiter
    before the title are ONE class. ':' and ',' after the bracket and every date-at-tail signature stay apart (arms A
    and C count by the class; arm B is untouched; no line becomes an entry by it)."""
    if len(sig) == 3 and sig[1] == "head" and sig[2] in (".", ""):
        return (sig[0], "head", ".")
    return sig


def _arms(items: list[_Item]) -> list[Run]:
    """R1 over the item stream: arm A (line + count), arm B (line + heading), arm C (count + heading)."""
    # heading scope: from a reference heading (or a reference section) to the next heading / ToC / section change, or
    # the second non-entry in a row
    # A reference section-path leaf is a heading too: its scope opens where the items enter that section and ends by
    # the same rules as a heading line's.
    scope = False
    scope_section: str | None = None
    others = 0
    prev: _Item | None = None
    for it in items:
        entering = it.ref_section and not (
            prev is not None and prev.ref_section and prev.section == it.section
        )
        prev = it
        if scope and it.section != scope_section:
            scope = False
        if entering:
            scope, others, scope_section = True, 0, it.section
        if it.kind == "ref_heading":
            scope, others, scope_section = True, 0, it.section
            continue
        if it.kind == "break":
            scope, others = False, 0
            continue
        if it.kind == "other":
            others += 1
            if others >= 2:
                scope = False
            continue
        others = 0
        it.headed = scope

    drop: dict[int, str] = {}
    seqs: list[list[int]] = []
    cur: list[int] = []
    gap = 0
    for idx, it in enumerate(items):
        if it.kind in ("break", "ref_heading"):
            seqs.append(cur)
            cur, gap = [], 0
            continue
        if it.kind == "other":
            gap += 1
            if gap > MAX_BRIDGE_LINES and cur:
                seqs.append(cur)
                cur = []
            continue
        if cur and (_sig_class(it.sig) != _sig_class(items[cur[0]].sig) or gap > MAX_BRIDGE_LINES):
            seqs.append(cur)
            cur = []
        cur.append(idx)
        gap = 0
    seqs.append(cur)
    for seq in seqs:
        strong = [j for j, x in enumerate(seq) if items[x].tier == "strong"]
        if strong:
            run = seq[strong[0] : strong[-1] + 1]
            if len(run) >= MIN_RUN_ENTRIES:
                for x in run:
                    drop.setdefault(x, ARM_CONSECUTIVE)
        stretch: list[int] = []
        for x in [*seq, None]:
            if x is not None and items[x].headed:
                stretch.append(x)
                continue
            if len(stretch) >= MIN_RUN_ENTRIES:
                for y in stretch:
                    drop.setdefault(y, ARM_HEADED_COUNT)
            stretch = []
    for idx, it in enumerate(items):
        if it.kind == "entry" and it.tier == "strong" and it.headed:
            drop.setdefault(idx, ARM_HEADING)
    runs: list[Run] = []
    cur_arm: str | None = None
    cur_entries: list[Entry] = []
    for idx, it in enumerate(items):
        arm = drop.get(idx)
        if arm is None:
            if it.kind != "other" and cur_entries:
                runs.append(Run(cur_arm or "", tuple(cur_entries)))
                cur_entries, cur_arm = [], None
            continue
        if cur_entries and arm != cur_arm:
            runs.append(Run(cur_arm or "", tuple(cur_entries)))
            cur_entries = []
        cur_arm = arm
        cur_entries.append(Entry(it.start, it.end, it.tier, it.sig, it.lines, it.script, it.fields))
    if cur_entries:
        runs.append(Run(cur_arm or "", tuple(cur_entries)))
    return runs


def find_runs_in_text(
    buffer: str,
    base: int = 0,
    ref_sections: Sequence[tuple[int, int]] = (),
    sections: Sequence[tuple[int, int, str | None]] = (),
) -> list[Run]:
    """The dropped entries of ``buffer`` (canon ``base`` onward), grouped by arm. ``ref_sections`` = canon spans of
    chunks whose section-path leaf is a reference heading (an entry starting inside one is headed); ``sections`` =
    every chunk's (start, end, section path), for the heading scope's section change."""
    return _find(buffer, base, ref_sections, sections)[0]


def _find(
    buffer: str,
    base: int,
    ref_sections: Sequence[tuple[int, int]],
    sections: Sequence[tuple[int, int, str | None]],
) -> tuple[list[Run], dict[str, Counter]]:
    raw_lines: list[tuple[int, int, str]] = []
    off = 0
    for ln in buffer.split("\n"):
        raw_lines.append((base + off, base + off + len(ln), ln))
        off += len(ln) + 1
    lines = _classify(raw_lines)
    census: dict[str, Counter] = {}
    items = _line_units(buffer, base, lines, census)
    sec_starts = [s for s, _e, _p in sections]

    def section_at(pos: int) -> str | None:
        i = bisect.bisect_right(sec_starts, pos) - 1
        if i >= 0 and sections[i][0] <= pos < sections[i][1]:
            return sections[i][2]
        return None

    for it in items:
        if sections:
            it.section = section_at(it.start)
        it.ref_section = bool(ref_sections) and any(s <= it.start < e for s, e in ref_sections)
    runs = _arms(items)
    # census (counts only): every entry read by tier x arm ('kept' = no run evidence) x signature x script x single /
    # joined; an entry kept for want of run evidence is also a near-entry 'R1'
    arm_of = {(e.start, e.end): r.arm for r in runs for e in r.entries}
    ent = census.setdefault("entries", Counter())
    near = census.setdefault("near_entries", Counter())
    for it in items:
        if it.kind != "entry":
            continue
        arm = arm_of.get((it.start, it.end), "kept")
        shape = "joined" if it.lines > 1 else "single"
        ent[f"{it.tier}|{arm}|{_sig_key(it.sig)}|{it.script}|{shape}"] += 1
        if arm == "kept":
            near[f"R1|{it.script}"] += 1
    return runs, census


def _sig_key(sig: tuple) -> str:
    if not sig:
        return "-"
    sf, pos, delim = sig
    return f"{'sf' if sf else 'nat'}.{pos}.{ {'.': 'dot', ',': 'comma', ':': 'colon', '': 'none'}.get(delim, '?') }"


def find_runs(chunks: Sequence[DocChunk]) -> Runs:
    """The document's dropped entries over its text / table chunks (pure)."""
    base, buffer = canon_view(chunks)
    ref_sections = [
        (c.char_start, c.char_end) for c in chunks if section_is_reference(c.section_path)
    ]
    sections = sorted(
        (c.char_start, c.char_end, c.section_path) for c in chunks if c.kind in ("text", "table")
    )
    runs, census = _find(buffer, base, ref_sections, sections)
    return Runs(runs, census)


_CHUNKS_SQL = sqltext(
    "SELECT chunk_id, seq, kind::text AS kind, char_start, char_end, text, section_path, language"
    " FROM km.chunks WHERE doc_id = :d AND kind::text IN ('text', 'table') ORDER BY char_start, seq"
)


def load_doc_chunks(conn: Any, doc_id: Any) -> list[DocChunk]:
    """Every text / table chunk of the document (one indexed read, chunks_doc_idx)."""
    return [
        DocChunk(
            chunk_id=str(r.chunk_id),
            seq=int(r.seq),
            kind=str(r.kind),
            char_start=int(r.char_start),
            char_end=int(r.char_end),
            text=str(r.text),
            section_path=r.section_path,
            language=str(r.language or "und"),
        )
        for r in conn.execute(_CHUNKS_SQL, {"d": doc_id}).all()
    ]


# --------------------------------------------------------------------------- the rule


def claim_anchor(rec: Mapping[str, Any]) -> tuple[int, int] | None:
    """The claim's support VALUE ANCHOR (canon), or its whole span when it has none (a v1 payload, or a None
    anchor); None when neither is readable."""
    sup = rec.get("support")
    va = sup.get("value_anchor") if isinstance(sup, Mapping) else None
    if isinstance(va, list | tuple) and len(va) == 2:
        try:
            return int(va[0]), int(va[1])
        except (TypeError, ValueError):
            pass
    return claim_span(rec)


def claim_span(rec: Mapping[str, Any]) -> tuple[int, int] | None:
    """The claim's CITED span (canon), None when it is not readable."""
    try:
        return int(rec["char_start"]), int(rec["char_end"])
    except (KeyError, TypeError, ValueError):
        return None


def claim_entry(runs: Runs, rec: Mapping[str, Any]) -> tuple[str, Entry] | None:
    """D1: the dropped entry whose field hull holds BOTH the claim's value anchor (else its whole span) AND its cited
    span; None (kept) when either is unreadable or they lie outside one entry."""
    anchor = claim_anchor(rec)
    span = claim_span(rec)
    if anchor is None or span is None:
        return None
    hit = runs.entry_of(*anchor)
    if hit is None:
        return None
    _arm, entry = hit
    return hit if entry.start <= span[0] and span[1] <= entry.end else None


def relation_spans(chunk: DocChunk | None, quote: Any) -> list[tuple[int, int]]:
    """Where a staged relation's quote stands in its chunk, canon: EVERY exact occurrence (a list printed twice, as
    text layer and figure text, repeats its entries); with none, the facts' locate ladder (one unique place); empty
    when it does not locate (such a relation is kept)."""
    if chunk is None or not isinstance(quote, str) or not quote:
        return []
    out: list[tuple[int, int]] = []
    i = chunk.text.find(quote)
    while i >= 0:
        out.append((chunk.char_start + i, chunk.char_start + i + len(quote)))
        i = chunk.text.find(quote, i + 1)
    if out:
        return out
    from km.claims.extract import _fa_tier_applies, _locate_quote

    sp = _locate_quote(chunk.text, quote, fa_tier=_fa_tier_applies({"language": chunk.language}))
    return [] if sp is None else [(chunk.char_start + sp[0], chunk.char_start + sp[1])]


def relation_in_run(runs: Runs, chunk: DocChunk | None, quote: Any) -> bool:
    """True when the quote locates and EVERY place it stands lies inside a dropped entry (D2)."""
    spans = relation_spans(chunk, quote)
    return bool(spans) and all(runs.arm_of(s, e) is not None for s, e in spans)


def _role_of(entry: Entry, start: int, end: int) -> str:
    for a, b, role in entry.fields:
        if a <= start and end <= b:
            return role
    return "delim"


def _work_subject(entry: Entry, surface: str, buffer_of: Callable[[int, int], str]) -> bool:
    """D4: the claim's subject stands in the entry's TITLE slot (the cited work itself)."""
    s = surface.strip().casefold()
    if not s:
        return False
    for a, b, role in entry.fields:
        if role == "title" and s in buffer_of(a, b).casefold():
            return True
    return False


@dataclass
class ReferenceEntryReport:
    """Per-document census → the ``claim.reference_entry_drop`` audit ref. Counts and ids only (no text)."""

    flags: dict[str, bool] = field(default_factory=dict)
    runs: int = 0
    runs_by_arm: dict[str, int] = field(default_factory=dict)
    entries: int = 0
    claims_seen: int = 0
    claims_would_drop: int = 0
    claims_dropped: int = 0
    claims_by_arm: dict[str, int] = field(default_factory=dict)
    #: r2 (D4): would-drop claims by the field role their anchor stands in, and those whose subject is the cited work
    claims_by_role: dict[str, int] = field(default_factory=dict)
    claims_work_subject: int = 0
    relations_seen: int = 0
    relations_would_drop: int = 0
    #: subjects (cleaned casefold surface, language) whose EVERY staged claim lies in a dropped entry
    subjects_all_in_runs: int = 0
    #: r2 census: entries read, by 'tier|signature|script|single-or-joined', and near-entries kept, by 'first failed
    #: property|script' (E2 .. E6 of a candidate's text, J3 a join, R1 an entry with no run evidence)
    entries_read: dict[str, int] = field(default_factory=dict)
    near_entries: dict[str, int] = field(default_factory=dict)
    #: review r1 (scope): the number of chunks a PARTIAL resolve read (only_chunks), None for a whole document. Every
    #: count of a partial row is relative to those chunks' staged claims (the runs are always the whole document's).
    only_chunks: int | None = None
    detector_error: str | None = None
    examples: list[dict] = field(default_factory=list)
    #: the narrow rule: would-drop by the part of the entry the claim is filed under and by the claim's language, the
    #: claims dropped under its own lever, and bounded ids
    subject_on: bool = False
    subject_by_part: dict[str, int] = field(default_factory=dict)
    subject_by_language: dict[str, int] = field(default_factory=dict)
    subject_dropped: int = 0
    #: a defect in the narrow rule: its class (the claims it met are kept)
    subject_error: str | None = None
    subject_examples: list[str] = field(default_factory=list)

    def configure(self, *, drop: bool, subject: bool = False) -> None:
        self.flags = {"drop": bool(drop)}
        self.subject_on = bool(subject)

    def degradation_detail(self) -> dict:
        """The instrumented-events row's detail: counts only."""
        return {
            "detector_version": DETECTOR_VERSION,
            "runs": self.runs,
            "entries": self.entries,
            "claims_dropped": self.claims_dropped,
            "subject_dropped": self.subject_dropped,
            "relations_in_runs": self.relations_would_drop,
            "subjects_all_in_runs": self.subjects_all_in_runs,
        }

    def audit_ref(self, *, doc_id: Any, run_id: Any, rv: str) -> dict:
        return {
            "doc_id": str(doc_id),
            "run_id": str(run_id) if run_id else None,
            "resolver_version": rv,
            "detector_version": DETECTOR_VERSION,
            "lexicon_sha256": lexicon_sha256(),
            "flags": dict(self.flags),
            "runs": self.runs,
            "runs_by_arm": dict(sorted(self.runs_by_arm.items())),
            "entries": self.entries,
            "claims": {
                "seen": self.claims_seen,
                "would_drop": self.claims_would_drop,
                "dropped": self.claims_dropped,
                "by_arm": dict(sorted(self.claims_by_arm.items())),
                "by_role": dict(sorted(self.claims_by_role.items())),
                "work_subject": self.claims_work_subject,
            },
            "relations": {"seen": self.relations_seen, "would_drop": self.relations_would_drop},
            "subjects_all_in_runs": self.subjects_all_in_runs,
            "entries_read": dict(sorted(self.entries_read.items())),
            "near_entries": dict(sorted(self.near_entries.items())),
            "only_chunks": self.only_chunks,
            "detector_error": self.detector_error,
            "examples": list(self.examples),
            "subject": {
                "drop": self.subject_on,
                "would_drop": sum(self.subject_by_part.values()),
                "dropped": self.subject_dropped,
                "by_part": dict(sorted(self.subject_by_part.items())),
                "by_language": dict(sorted(self.subject_by_language.items())),
                "claim_ids": list(self.subject_examples),
                "error": self.subject_error,
            },
        }


def _positions(
    staged: list[tuple[Any, dict]],
    runs: Runs,
    chunks_by_id: Mapping[str, DocChunk],
    *,
    drop: bool,
    report: ReferenceEntryReport,
    subject: bool = False,
) -> tuple[Positions, Positions]:
    """Count the original rows, returning enabled exclusions in the original coordinate system."""
    from km.claims.entity_lint import clean_mint_surface

    report.runs = len(runs.runs)
    report.entries = runs.entry_count
    for r in runs.runs:
        report.runs_by_arm[r.arm] = report.runs_by_arm.get(r.arm, 0) + 1
    for k, v in runs.census.get("entries", Counter()).items():
        report.entries_read[k] = report.entries_read.get(k, 0) + v
    for k, v in runs.census.get("near_entries", Counter()).items():
        report.near_entries[k] = report.near_entries.get(k, 0) + v

    def text_of(a: int, b: int) -> str:
        for ch in chunks_by_id.values():
            if ch.char_start <= a and b <= ch.char_end:
                return ch.text[a - ch.char_start : b - ch.char_start]
        return ""

    canon: list[tuple[int, str]] = []

    def field_text(a: int, b: int) -> str:
        """The canon, read once and only for a claim whose property the narrow rule knows: an entry may run over two
        chunks."""
        if not canon:
            canon.append(canon_view(chunks_by_id.values()))
        base, buffer = canon[0]
        return buffer[a - base : b - base]

    def misfiled(claim: dict, entities: Any, entry: Entry, anchor: tuple[int, int]) -> str | None:
        """The narrow rule on one claim. A defect keeps the claim and is counted; it never stops the stage."""
        try:
            part = reference_subject.misfiled(
                claim, entities or (), entry.fields, anchor, entry.end, field_text
            )
            if part is None:
                return None
            first = min(r.start for r in runs.runs)
            start = canon[0][0]
            opening = field_text(start, min(first, start + reference_subject.OPENING_CHARS))
            own = any(
                r == "title" and reference_subject.own_entry(field_text(a, b), opening)
                for a, b, r in entry.fields
            )
            return None if own else part
        except Exception as exc:  # noqa: BLE001 — a defect in a drop rule keeps the fact
            report.subject_error = type(exc).__name__
            return None

    subjects: dict[tuple[str, str], list[bool]] = {}
    claims: Positions = set()
    relations: Positions = set()
    for chunk_id, payload in staged:
        cid = str(chunk_id)
        for i, c in enumerate(payload.get("claims") or []):
            report.claims_seen += 1
            hit = claim_entry(runs, c)
            key = (
                clean_mint_surface(str(c.get("entity_surface") or "")).casefold(),
                str(c.get("language") or ""),
            )
            subjects.setdefault(key, []).append(hit is not None)
            if hit is None:
                continue
            arm, entry = hit
            report.claims_would_drop += 1
            report.claims_by_arm[arm] = report.claims_by_arm.get(arm, 0) + 1
            anchor = claim_anchor(c) or (entry.start, entry.start)
            role = _role_of(entry, *anchor)
            report.claims_by_role[role] = report.claims_by_role.get(role, 0) + 1
            if _work_subject(entry, str(c.get("entity_surface") or ""), text_of):
                report.claims_work_subject += 1
            part = misfiled(c, payload.get("entities"), entry, anchor)
            if part is not None:
                report.subject_by_part[part] = report.subject_by_part.get(part, 0) + 1
                lang = str(c.get("language") or "und")
                report.subject_by_language[lang] = report.subject_by_language.get(lang, 0) + 1
                if len(report.subject_examples) < MAX_SUBJECT_IDS:
                    report.subject_examples.append(str(c.get("claim_id")))
                if subject:
                    report.subject_dropped += 1
                    claims.add((cid, i))
            if drop:
                report.claims_dropped += 1
                claims.add((cid, i))
            if len(report.examples) < MAX_EXAMPLES:
                report.examples.append(
                    {
                        "claim_id": str(c.get("claim_id")),
                        "chunk_id": str(chunk_id),
                        "arm": arm,
                        "applied": bool(drop),
                    }
                )
        for i, rel in enumerate(payload.get("relations") or []):
            report.relations_seen += 1
            q = rel.get("quote") if isinstance(rel, Mapping) else None
            if relation_in_run(runs, chunks_by_id.get(str(chunk_id)), q):
                report.relations_would_drop += 1
                if drop:
                    relations.add((cid, i))
    report.subjects_all_in_runs = sum(1 for v in subjects.values() if v and all(v))
    return claims, relations


def decide_staged(
    staged: list[tuple[Any, dict]],
    runs: Runs,
    chunks_by_id: Mapping[str, DocChunk],
    *,
    drop: bool,
    report: ReferenceEntryReport,
) -> list[tuple[Any, dict]]:
    """Record every staged claim and relation; with ``drop`` return the staged list WITHOUT those inside a dropped
    entry (D1, D2; a changed payload is a fresh dict; the input is never mutated), else the input list itself. Pure."""
    return exclude(staged, *_positions(staged, runs, chunks_by_id, drop=drop, report=report))


def plan_exclusions(
    conn: Any,
    cfg: Mapping | None,
    *,
    doc_id: Any,
    staged: list[tuple[Any, dict]],
    only_chunks: Sequence[Any] | None = None,
) -> tuple[Positions, Positions, ReferenceEntryReport]:
    """Read the whole reference context but evaluate only the supplied rows."""
    drop, subject = drop_enabled(cfg), subject_drop_enabled(cfg)
    scope = len(only_chunks) if only_chunks else None
    report = ReferenceEntryReport(only_chunks=scope)
    report.configure(drop=drop, subject=subject)
    chunks = load_doc_chunks(conn, doc_id)
    try:
        runs = find_runs(chunks)
        claims, relations = _positions(
            staged,
            runs,
            {c.chunk_id: c for c in chunks},
            drop=drop,
            report=report,
            subject=subject,
        )
    except Exception as exc:
        if drop:
            raise
        log.warning(
            "reference_runs: detector defect on doc %s (lever off): %s", doc_id, type(exc).__name__
        )
        report = ReferenceEntryReport(only_chunks=scope)
        report.configure(drop=False, subject=subject)
        report.detector_error = type(exc).__name__
        return set(), set(), report
    return claims, relations, report


def apply_to_staged(
    conn: Any,
    cfg: Mapping | None,
    *,
    doc_id: Any,
    staged: list[tuple[Any, dict]],
    only_chunks: Sequence[Any] | None = None,
) -> tuple[list[tuple[Any, dict]], ReferenceEntryReport]:
    """Standalone reference-only view: read the lever (strict, either state), the document's chunks, its runs; census every staged
    claim and relation; return the staged list to mint from. Lever OFF: the INPUT list itself (today's minting byte
    for byte); a detector defect is then recorded on the census (its class name) and never reaches the mint. Lever ON:
    the filtered list; a detector defect fails the stage (loudly, like every strict lever)."""
    claims, relations, report = plan_exclusions(
        conn, cfg, doc_id=doc_id, staged=staged, only_chunks=only_chunks
    )
    return exclude(staged, claims, relations), report


def filter_relations(
    conn: Any,
    cfg: Mapping | None,
    *,
    doc_id: Any,
    extractions: list[tuple[Any, dict]],
    only_chunks: Sequence[Any] | None = None,
) -> tuple[list[tuple[Any, dict]], int | None]:
    """Standalone relation-only view: with the lever ON, the extractions without the relations whose quote lies inside a dropped
    entry, and how many were dropped IN THE JOB'S SCOPE (``only_chunks`` when partial: the relations relate walks);
    OFF: the input itself and None (no read)."""
    if not drop_enabled(cfg):
        return extractions, None
    _, relations, _ = plan_exclusions(
        conn, cfg, doc_id=doc_id, staged=extractions, only_chunks=only_chunks
    )
    in_scope = {str(c) for c in only_chunks} if only_chunks else None
    dropped = sum(in_scope is None or cid in in_scope for cid, _ in relations)
    return exclude(extractions, set(), relations), dropped
