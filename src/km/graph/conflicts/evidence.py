"""M-4's CODE-CHECKED DOCUMENT EVIDENCE (DESIGN-KG 1.8.3; R-147-43 (a), R-147-70, R-147-74; P-1 TEXT-B signed, R-147-82).

THREE CLASSES, each checked by code and stored on the act row with its span, never by inference. ONLY THE CITED SPAN IS
READ ("found in the cited span", INV.03; controller D-2231): what its passage says around it is no evidence, and no side
carries the passage. A fact cites a LINE of its document (support-v2.10), which may begin or end inside a sentence, so S-b and
S-c read a span only when THE WHOLE SPAN IS ONE WHOLE SENTENCE: it opens with a capital letter and closes with its full stop
or exclamation mark. What was cut off ("If the | limit of 40 bar was replaced by 55 bar | for pump B only") is not known, and what
another sentence of the span says of this one ("This is not correct.") is not read: either is no evidence.

S-a  a recorded VERSION LINK between the two facts' documents: the older document's ``version_kept_of`` names the newer
     one (migration 0087: the pointer stands on the row that was KEPT). The newer document's fact wins.
S-b  an EXPLICIT REPLACEMENT STATEMENT in the winner's cited span. (value) one sentence says that the winner's value
     replaces the loser's: the cue's two objects ARE the two values, with nothing but glue between, nothing before them but
     the property's own words, and nothing after them but where or when. (document) the sentence says that THIS document
     replaces the loser's, and names it by a hard identifier with its edition, or by its whole title, alone or in a list of
     documents so named.
S-c  an EFFECTIVE DATE: the sentence says the winner's value and an effective-date cue with a date that code parses, and
     nothing else but the property's own words (so the date is the value's, not a contract's beside it); the date is
     already reached, nothing ends its period, it is later than the loser's document date; the two facts' scopes are equal.

NEVER: a newer document date alone, a higher authority alone, the verifier's opinion. Every check FAILS CLOSED: a
sentence of another shape, an unknown date, a language with no list, a voided or reversed cue, a replacement the same
span takes back, two directions at once: no evidence.

Pure: no I/O. ``EvidenceSide`` is filled by the caller from rows it read."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from typing import Any, Literal

from km.claims.compare import date_interval
from km.claims.hardid import normalize_identifier
from km.graph.conflicts import cues
from km.graph.conflicts.values import norm_text, value_extents

__all__ = [
    "EvidenceSide",
    "Replacement",
    "document_identifiers",
    "find_replacement",
    "one_direction",
]

#: A title names a document only when it is specific: at least this many words AND this many letters or digits.
TITLE_MIN_WORDS = 3
TITLE_MIN_CHARS = 16

#: A line break ends no sentence: the text of a page is wrapped.
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_CLOSED = re.compile(r"[.!][\s)\]\"'»”]*$")
#: The dash of an edition ("12.1.005 – 88"), with the spaces a typesetter puts round it.
_EDITION_DASH = re.compile(r"(?<=\d)\s*[–—]\s*(?=\d)")
_EDGE = " -–—:*•\"'«»()[]"
#: Stands for what was read already (a value, the property's words): no word character, one per character.
_FILL = "\u25a1"


@dataclass(frozen=True)
class EvidenceSide:
    """One statement as the checks read it. ``wording``: its property's words, which may stand beside its value."""

    claim_id: str
    doc_id: uuid.UUID
    chunk_id: uuid.UUID | None
    language: str
    value_type: str
    value_norm: Any
    value_raw: str
    quote: str
    scope: dict
    doc_date: date | None
    version_kept_of: uuid.UUID | None
    title: str | None
    identifiers: tuple[str, ...]
    wording: str = ""


@dataclass(frozen=True)
class Replacement:
    """Evidence that ``winner`` replaces ``loser``. ``record()`` is what the act row keeps: ids, the cue's id and
    offsets into the winner's cited span, never text."""

    kind: str  # "S-a" | "S-b.value" | "S-b.document" | "S-c"
    winner: str
    loser: str
    winner_chunk: uuid.UUID | None = None
    cue: str | None = None
    where: str | None = None  # "span"
    start: int | None = None
    end: int | None = None
    effective: str | None = None
    loser_doc_date: str | None = None

    def record(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind, "winner": self.winner, "loser": self.loser}
        if self.winner_chunk is not None:
            out["chunk_id"] = str(self.winner_chunk)
        for k in ("cue", "where", "start", "end", "effective", "loser_doc_date"):
            v = getattr(self, k)
            if v is not None:
                out[k] = v
        return out


@dataclass(frozen=True)
class _Sentence:
    """``start`` / ``end``: the sentence in its cited span. ``text``: normalised. ``whole``: it opens with a capital letter (a
    digit may follow what was cut off) and closes with its mark."""

    start: int
    end: int
    text: str
    whole: bool


def _split(text: str) -> Iterator[_Sentence]:
    """A break at every sentence mark followed by a space: an abbreviation makes two of one (evidence is missed), two
    sentences are never read as one."""
    pos = 0
    for lo, hi in [
        *((m.start(), m.end()) for m in _SENTENCE.finditer(text)),
        (len(text), len(text)),
    ]:
        raw = text[pos:lo]
        if any(ch.isalnum() for ch in raw):
            first = next(ch for ch in raw if ch.isalnum())
            yield _Sentence(pos, lo, norm_text(raw), first.isupper() and bool(_CLOSED.search(raw)))
        pos = hi


def _statement(text: str) -> _Sentence | None:
    """The one whole sentence a cited span is, or None."""
    got = list(_split(text))
    return got[0] if len(got) == 1 and got[0].whole else None


def _word(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w)(?:{pattern})(?!\w)")


def _all_of(text: str, *patterns: str) -> bool:
    """Is ``text`` nothing but punctuation, fillers and words of ``patterns``?"""
    left = text
    for p in patterns:
        left = _word(p).sub(" ", left)
    return re.search(r"\w", left) is None


@lru_cache(maxsize=8192)
def _span(quote: str, language: str) -> _Sentence | None:
    """The statement of a cited span that may hold a replacement; None where the language has no lists or where it takes
    something back (``cues.UNDONE``). Cached: a hub's statement is read once per partner."""
    if language not in cues.CUE_LANGUAGES:
        return None
    sn = _statement(quote)
    if sn is None or "?" in sn.text or _word(cues.UNDONE[language]).search(sn.text):
        return None
    return sn if any(c.regex().search(sn.text) for c in cues.replacement_cues(language)) else None


def _hits(text: str, language: str) -> list[tuple[cues.ReplacementCue, int, int]]:
    """The replacement cues of one sentence. Two cues: none (code cannot tell which of them speaks of what)."""
    out = [
        (c, m.start(), m.end())
        for c in cues.replacement_cues(language)
        for m in c.regex().finditer(text)
    ]
    return out if len(out) == 1 else []


def _masked(text: str, spans: Iterable[tuple[int, int]], words: Iterable[str]) -> str:
    """``text`` with the values and the property's own words replaced by fillers of the same length."""
    out = list(text)
    for w in words:
        if w:
            spans = [
                *spans,
                *(m.span() for m in re.finditer(rf"(?<!\w){re.escape(w)}(?!\w)", text)),
            ]
    for a, b in spans:
        out[a:b] = _FILL * (b - a)
    return "".join(out)


def _future(text: str, language: str, today: date) -> bool:
    """Does the sentence name a day that has not come?"""
    for m in re.finditer(cues.DATE[language], text):
        got = _written_date(m.group(0), language)
        if got is not None and got[0] > today:
            return True
    return False


def _by_version_link(w: EvidenceSide, loser: EvidenceSide) -> Replacement | None:
    if w.doc_id == loser.doc_id or loser.version_kept_of != w.doc_id:
        return None
    if w.version_kept_of == loser.doc_id:
        return None  # two links that contradict each other
    return Replacement("S-a", w.claim_id, loser.claim_id)


def _own_words(wordings: Iterable[str]) -> str:
    """The property's own words, as one more pattern for :func:`_all_of`."""
    return "|".join(sorted({re.escape(t) for w in wordings for t in w.split()})) or r"(?!)"


def _lead_ok(lead: str, language: str, own: str) -> bool:
    """What stands before the first value names the PROPERTY and nothing else: every word of it is the property's own, a
    word for a value, or glue. So there is no speaker, no condition, no denial and no thing that has the value ("Check that
    the limit of ...", "Pump B's limit of ...", "the 40 bar valve"). A date or an edition may open it ("In revision 3 ...")."""
    opening = re.match(rf"[\s\"'«»]*(?:{cues.TAIL[language]})(?!\w)\s*[,:]?", lead)
    if opening and _word(cues.PERIOD_ENDS[language]).search(opening.group(0)):
        return False  # "In the old version the limit of ...": what came after it is not said
    rest = lead[opening.end() :] if opening else lead
    if re.search(r"[,;:()\[\]–—]|\d", rest) or _word(cues.CONDITION[language]).search(rest):
        return False
    return _all_of(rest, cues.GLUE[language], own)


def _tail_ok(tail: str, language: str) -> bool:
    """Nothing after the last value but, at most twice, where or when ("in revision 3", "on 1 March 2019")."""
    one = rf"[\s,(]*(?:{cues.TAIL[language]})[\s)]*"
    return re.fullmatch(rf"[\s\"'«»)]*(?:{one}){{0,2}}[\s.;\"'«»)]*", tail) is not None


def _by_value(w: EvidenceSide, loser: EvidenceSide, today: date) -> Replacement | None:
    lang = w.language
    sn = _span(w.quote, lang)
    hits = [] if sn is None else [h for h in _hits(sn.text, lang) if not h[0].heading]
    if sn is None or not hits:
        return None
    sent = sn.text
    new, old = value_extents(sent, w), value_extents(sent, loser)
    if not new or not old or any(a < d and c < b for a, b in new for c, d in old):
        return None  # one place reads as both values: the text does not tell them apart
    if all(_word(p).search(sent) for p in cues.TWO_ENDS[lang]):
        return None  # a maximum beside a minimum: two properties
    ((cue, s, e),) = hits
    first, second = (new, old) if cue.new_side == "before" else (old, new)
    # each value stands ONLY on its own side of the cue
    if max(b for _a, b in first) > s or min(a for a, _b in second) < e:
        return None
    wordings = (norm_text(w.wording), norm_text(loser.wording))
    text = _masked(sent, [*new, *old], wordings)
    if _word(cues.VOID[lang]).search(text) or _future(text, lang, today):
        return None
    # the cue's two objects ARE the two values ("the 55 bar pump replaces the 40 bar pump" names two pumps)
    near, far = max(first), min(second)
    glue = cues.GLUE[lang]
    if (
        _all_of(text[near[1] : s], glue)
        and _all_of(text[e : far[0]], glue)
        and _lead_ok(text[: near[0]], lang, _own_words(wordings))
        and _tail_ok(text[far[1] :], lang)
    ):
        return _textual("S-b.value", w, loser, cue.id, sn)
    return None


def _textual(
    kind: str, w: EvidenceSide, loser: EvidenceSide, cue: str, sn: _Sentence
) -> Replacement:
    return Replacement(
        kind,
        w.claim_id,
        loser.claim_id,
        winner_chunk=w.chunk_id,
        cue=cue,
        where="span",
        start=sn.start,
        end=sn.end,
    )


def _name_key(name: str) -> str:
    """One name however its edition is joined on: "ISO 9001:2008" is "ISO 9001-2008"."""
    return _EDITION_DASH.sub("-", norm_text(name)).replace(":", "-")


def _document_names(side: EvidenceSide) -> set[str]:
    names = {_name_key(i) for i in side.identifiers if i}
    t = norm_text(side.title)
    if len(t.split()) >= TITLE_MIN_WORDS and sum(ch.isalnum() for ch in t) >= TITLE_MIN_CHARS:
        names.add(_name_key(t))
    return names


def _names_object(tail: str, names: set[str], language: str) -> bool:
    """Is the WHOLE rest of the sentence the replaced document's name, alone or in a list of documents each named by its
    hard identifier? "clause 5 of X", "X except clause 5", "Y, based on X": no."""
    body = tail.strip(_EDGE + ".,;")
    bare = re.sub(rf"^(?:{cues.OBJECT[language]}) ", "", body)
    if _name_key(body) in names or _name_key(bare) in names:
        return True
    parts = [
        re.sub(rf"^(?:{cues.OBJECT[language]}) ", "", p.strip(_EDGE))
        for p in re.split(r"[,;]\s+(?:and |и )?| and | и ", body)
    ]
    return any(_name_key(p) in names for p in parts) and all(_one_identifier(p) for p in parts)


def _one_identifier(text: str) -> bool:
    """Is ``text`` one hard identifier and nothing else?"""
    got = _harvest(text)
    return len(got) == 1 and normalize_identifier(text) == got[0]


def _by_document(w: EvidenceSide, loser: EvidenceSide) -> Replacement | None:
    """S-b's second arm. The cue's subject is THIS document: named so before the cue; or the cue opens the sentence, as in a
    foreword, and this document IS an edition of a standard (a list of references has the same line about others)."""
    lang = w.language
    sn = _span(w.quote, lang)
    if sn is None or w.doc_id == loser.doc_id:
        return None
    # its own name says nothing of which edition went
    names = _document_names(loser) - _document_names(w)
    if not names:
        return None
    for cue, s, e in _hits(sn.text, lang):
        if cue.new_side != "before":
            continue
        lead = sn.text[:s].strip(_EDGE)
        if not (
            w.identifiers if not lead else not cue.heading and re.fullmatch(cues.SELF[lang], lead)
        ):
            continue
        if _names_object(sn.text[e:], names, lang):
            return _textual("S-b.document", w, loser, cue.id, sn)
    return None


_ISO = re.compile(r"(\d{4})-(\d{2})(?:-(\d{2}))?(?!\d)")
_DMY = re.compile(r"(\d{1,2})[./](\d{1,2})[./](\d{4})(?!\d)")
_D_MON_Y = re.compile(
    r"(\d{1,2})(?:st|nd|rd|th|\.|º|er)?(?: de| of)? ([^\W\d_]+)(?: de|,)? (\d{4})(?!\d)"
)
_MON_D_Y = re.compile(r"([^\W\d_]+) (\d{1,2})(?:st|nd|rd|th)?,? (\d{4})(?!\d)")
_MON_Y = re.compile(r"([^\W\d_]+)(?: de)? (\d{4})(?!\d)")
_YEAR = re.compile(r"((?:19|20)\d{2})(?![\d/-]|\.\d)")


def _written_date(text: str, language: str) -> tuple[date, date] | None:
    """The date that OPENS ``text`` (normalised), as the days it names. ``03/04/2020`` is read only where day and
    month cannot be told apart by order in more than one way (a value over 12, or the dotted form, day first)."""

    def iv(y: int, m: int | None = None, d: int | None = None) -> tuple[date, date] | None:
        s = f"{y:04d}" + (f"-{m:02d}" if m else "") + (f"-{d:02d}" if d else "")
        return date_interval(s)

    if m := _ISO.match(text):
        return iv(int(m[1]), int(m[2]), int(m[3]) if m[3] else None)
    if m := _DMY.match(text):
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        if "/" in m[0] and a <= 12 and b <= 12 and a != b:
            return None
        return iv(y, b, a) if b <= 12 else iv(y, a, b)
    if (m := _D_MON_Y.match(text)) and (mon := cues.month_number(language, m[2])):
        return iv(int(m[3]), mon, int(m[1]))
    if (m := _MON_D_Y.match(text)) and (mon := cues.month_number(language, m[1])):
        return iv(int(m[3]), mon, int(m[2]))
    if (m := _MON_Y.match(text)) and (mon := cues.month_number(language, m[1])):
        return iv(int(m[2]), mon)
    if m := _YEAR.match(text):
        return iv(int(m[1]))
    return None


_Effective = tuple[str, date, date, _Sentence]
_A_YEAR = re.compile(r"(?<![\w.,])(?:19|20)\d{2}(?![\w]|[.,]\d)")


def _effective(side: EvidenceSide) -> _Effective | Literal["unreadable"] | None:
    """The ONE effective date of a cited span: ``(cue id, first day, last day, its sentence)``; ``None`` when it states
    none; ``"unreadable"`` when it has a cue code cannot read, two different dates, or an end to the period."""
    lang = side.language
    found: list[_Effective] = []
    dates: list[str] = []
    spans: list[tuple[int, int]] = []  # of the cue and its date, while the span is one sentence
    for sn in _split(side.quote):
        for cue_id, pat in cues.effective_cues(lang):
            for m in re.finditer(rf"(?<![\w-])(?:{pat})(?!\w)", sn.text):
                rest = sn.text[m.end() :].lstrip(" :,")
                got = _written_date(rest, lang)
                d = re.match(cues.DATE[lang], rest)
                if got is None or d is None or _word(cues.VOID[lang]).search(sn.text):
                    return "unreadable"
                if _A_YEAR.fullmatch(d.group(0)[:4]) and d.group(0)[4:5] != "-":
                    # a bare year: only after a word that opens a period
                    if re.search(rf"(?<!\w){cues.BEFORE_A_YEAR[lang]}$", m.group(0)) is None:
                        return "unreadable"
                after = rest[d.end() :].lstrip()
                if after and not re.match(
                    rf"[.,;:)\]\"'»]|(?:{cues.AFTER_A_DATE[lang]})(?!\w)", after
                ):
                    return "unreadable"  # "2000 hours", "2019 - 2021", "2019 to 2021"
                found.append((cue_id, got[0], got[1], sn))
                dates.append(d.group(0))
                spans.append((m.start(), len(sn.text) - len(rest) + d.end()))
    if not found:
        return None
    whole = norm_text(side.quote)
    if (
        "?" in whole
        or _word(cues.UNDONE[lang]).search(whole)
        or _word(cues.PERIOD_ENDS[lang]).search(whole)
        or len({f[1:3] for f in found}) > 1
    ):
        return "unreadable"
    # any other year of the span may be the end of the period: code cannot tell
    mine = {
        y
        for d in dates
        for y in _A_YEAR.findall(d.replace("-", " ").replace(".", " ").replace("/", " "))
    }
    extents = value_extents(whole, side)
    if set(_A_YEAR.findall(_masked(whole, extents, ()))) - mine:
        return "unreadable"
    sn = _statement(side.quote)
    if sn is None or len(found) != 1 or not extents:
        return "unreadable"
    # the value, the cue with its date, and the property's own words: so the date is the value's
    rest = _masked(whole, [*extents, *spans], (norm_text(side.wording),))
    if not _all_of(
        rest, cues.GLUE[lang], cues.AFTER_A_DATE[lang], _own_words((norm_text(side.wording),))
    ):
        return "unreadable"
    return found[0]


def _by_effective_date(w: EvidenceSide, loser: EvidenceSide, today: date) -> Replacement | None:
    if loser.doc_date is None or w.scope != loser.scope or w.doc_id == loser.doc_id:
        return None
    if w.language not in cues.CUE_LANGUAGES:
        return None
    got = _effective(w)
    if got is None or got == "unreadable":
        return None
    cue_id, first, last, sn = got
    if last > today or loser.doc_date >= first or not value_extents(sn.text, w):
        return None  # not reached, not later, or said of something else than the value
    other = _effective(loser) if loser.language in cues.CUE_LANGUAGES else None
    if other == "unreadable" or (other is not None and other[2] >= first):
        return None  # the loser states its own effective date, not earlier than the winner's
    return Replacement(
        "S-c",
        w.claim_id,
        loser.claim_id,
        winner_chunk=w.chunk_id,
        cue=cue_id,
        where="span",
        start=sn.start,
        end=sn.end,
        effective=first.isoformat(),
        loser_doc_date=loser.doc_date.isoformat(),
    )


def find_replacement(a: EvidenceSide, b: EvidenceSide, *, today: date) -> tuple[Replacement, ...]:
    """Every piece of evidence, in BOTH directions."""
    out: list[Replacement] = []
    for w, x in ((a, b), (b, a)):
        for got in (
            _by_version_link(w, x),
            _by_value(w, x, today),
            _by_document(w, x),
            _by_effective_date(w, x, today),
        ):
            if got is not None:
                out.append(got)
    return tuple(out)


def one_direction(found: tuple[Replacement, ...]) -> tuple[Replacement, ...]:
    """The evidence when ALL of it names one winner; else nothing (two directions decide nothing)."""
    return found if len({r.winner for r in found}) == 1 else ()


#: A document whose title says one of these is ABOUT the standard it names, or changes it: it is not that standard.
_ABOUT = _word(
    r"amendments?|amd|corrigend\w+|cor|errat\w+|addend\w+|supplement\w*|annex|guides?|guidance|guidelines?|handbook|"
    r"comment\w*|expla\w+|introduction|overview|summary|checklist|training|course|presentation|slides?|notes?|"
    r"compar\w+|vs|versus|transition\w*|implement\w+|audit\w*|template|review|draft|proposal|according|compliance|"
    r"certificat\w+|declaration|report|"
    r"изменени\w+|поправк\w+|дополнени\w+|приложени\w+|комментар\w+|руководств\w+|пособи\w+|методическ\w+|обзор|"
    r"сравнени\w+|проект|поясн\w+|разъясн\w+|справочник|презентаци\w+|лекци\w+|курс|чек-лист|переход\w*|"
    r"внедрени\w+|соответстви\w+|сертификат|декларация|отчет|отчёт|согласно"
)
#: The edition an identifier carries. Without one it names every edition.
_EDITION = re.compile(r"(?:[:-](?:19|20)\d{2}|(?<=\d)-\d{2})$")


def _harvest(text: str) -> tuple[str, ...]:
    """The hard identifiers of ``text`` (km.claims.hardid's binding kinds: a number that names exactly one standard)."""
    from km.claims.hardid import harvest_binding_identifiers

    return tuple(
        sorted(
            {
                normalize_identifier(v)
                for vs in harvest_binding_identifiers(text).values()
                for v in vs
            }
        )
    )


def document_identifiers(title: str | None, filename: str | None) -> tuple[str, ...]:
    """The hard identifiers a document IS: the one that opens its title or its file name, with its edition. A document that
    names two, or is about the one it names ("Guide to ISO 9001:2008"), is none of them."""
    stem = re.sub(r"[_\s]+", " ", (filename or "").rsplit(".", 1)[0]).strip()
    out: set[str] = set()
    for s in (title or "", stem):
        found = _harvest(s)
        if len(found) > 1 or (found and _ABOUT.search(norm_text(s))):
            return ()
        opens = norm_text(normalize_identifier(s))
        out.update(i for i in found if opens.startswith(norm_text(i)) and _has_edition(i))
    return tuple(sorted(out)) if len({_name_key(i) for i in out}) == 1 else ()


def _has_edition(identifier: str) -> bool:
    """A two-digit edition is GOST's ("12.1.005-88"); for the others "-21" is a part."""
    m = _EDITION.search(identifier)
    return m is not None and (len(m.group(0)) == 5 or identifier.upper().startswith("ГОСТ"))
