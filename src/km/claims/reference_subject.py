"""OI-1304 follow-up (R-147-258): a cited work's title or year filed under its AUTHOR, its PLACE or its PUBLISHER.

The first rule (:mod:`km.claims.reference_runs`, D1) dropped every claim inside a reference entry; it also dropped the
right facts about the cited work. This narrower test reads the claim's SUBJECT against the fields of the ONE entry the
claim lies in (same detector, same run evidence) and drops only when both hold:

* THE SUBJECT is one name out of the entry's author field ('Lind', 'Lind, M.', 'M. Lind'; Han: one whole name), or the
  whole place or the whole publisher of its imprint. Tokens are compared, no word list is read, so it is the same in
  every script. Two names, a name with a year or with 'et al.' cite the WORK and match nothing.
* THE PROPERTY says, in nothing but words of :data:`_WORDS` (title; year, date, published; journal, volume, issue,
  number, pages, publisher, place; in ten languages), that it describes the work, and the value stands in the field of
  the entry that word belongs to: a title word over the title, a date word over the date, a source word over neither.
  ANY OTHER WORD KEEPS THE CLAIM: 'born', 'dissertation', 'headquarters', 'won the prize in', a word not listed.

NEVER dropped: a claim about the cited work, its journal or its conference (another subject); a value that touches the
author field; the place of a publisher and the publisher of a place; a claim whose scope names something the entry
prints outside its author field (:func:`_names_work`: letters and digits only are compared, so quotes, dashes and a
title the parse cut in two do not matter); a subject that also stands in the title, or that the extraction records as
a document or a standard; an entry that is THIS document's own citation (its title is printed in the document's
opening, outside every entry). Facts about the document's own authors stand outside its reference entries and are
never reached; a wrong fact made of an entry in which they cite themselves is a wrong fact like any other.

KNOWN LIMIT: a staff list that reads as reference entries ('Lind, M. (2011). Director. Shore Institute, 12, 45-67.') has
the job in the title slot, so 'title: Director' is dropped with the rule on.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from km.claims import catch_all_twin

#: What a title must hold to be recognised in the document's opening, and how much of the document that is.
OWN_TITLE_MIN = 12
OPENING_CHARS = 3000
#: The letters and digits a scope value must hold to be read as the name of the cited work.
SCOPE_TITLE_MIN = 6

AUTHOR = "author"
IMPRINT = "imprint"

TITLE, DATE, SOURCE = "title", "date", "source"
#: The words that DROP, by the field they belong to (en, ru, es, zh, fa, ar, de, fr, it, pt).
_WORDS: dict[str, tuple[str, ...]] = {
    TITLE: (
        *("title", "заглавие", "название", "título", "titulo", "标题", "题名", "篇名", "عنوان", "العنوان"),
        *("titel", "titre", "titolo"),
    ),
    DATE: (
        *("year", "date", "published", "год", "дата", "опубликовано", "año", "fecha", "publicado", "年份", "年"),
        *("日期", "出版年", "出版年份", "出版日期", "发表年份", "发表时间", "发表日期", "سال", "تاریخ", "منتشر"),
        *("سنة", "السنة", "تاريخ", "التاريخ", "jahr", "datum", "erscheinungsjahr", "publikationsjahr"),
        *("veröffentlichungsjahr", "erscheinungsdatum", "veröffentlicht", "année", "date", "publié", "anno"),
        *("data", "pubblicato", "ano"),
    ),
    SOURCE: (
        *("journal", "volume", "vol", "issue", "number", "no", "pages", "page", "publisher", "place"),
        *("журнал", "том", "выпуск", "номер", "страницы", "страница", "объем", "объём", "издательство", "место"),
        *("revista", "volumen", "número", "páginas", "página", "editorial", "lugar"),
        *("期刊", "期刊名", "刊名", "卷", "期", "卷号", "期号", "页码", "页", "页数", "出版社", "出版地", "发表于"),
        *("مجله", "نشریه", "جلد", "دوره", "شماره", "صفحات", "صفحه", "ناشر", "محل", "مکان"),
        *("مجلة", "المجلة", "المجلد", "مجلد", "العدد", "عدد", "رقم", "الصفحات", "صفحات", "الناشر", "مكان", "المكان"),
        *("zeitschrift", "band", "heft", "ausgabe", "nummer", "seiten", "seite", "verlag", "ort", "erscheinungsort"),
        *("revue", "tome", "numéro", "page", "éditeur", "lieu"),
        *("rivista", "fascicolo", "numero", "pagine", "editore", "luogo"),
        *("periódico", "fascículo", "editora", "local"),
        "published",  # 'published in': over a date it is DATE's
    ),
}  # fmt: skip
#: Words that may stand beside one of :data:`_WORDS` and drop nothing alone.
_BESIDE = (
    *("of", "in", "the", "publication", "публикации", "издания", "выпуска", "в", "de", "del", "la", "du", "di", "da"),
    *("publicación", "publicação", "edición", "edição", "pubblicazione", "edizione", "der", "des", "نشر", "النشر"),
    *("انتشار", "چاپ", "در", "في"),
)  # fmt: skip
WORDS = {k: frozenset(catch_all_twin.fold(w) for w in v) for k, v in _WORDS.items()}
_ANY = frozenset().union(*WORDS.values(), (catch_all_twin.fold(w) for w in _BESIDE))
_TOKEN_RE = re.compile(r"[^\W\d_]+")
_JOINERS = frozenset(
    {"and", "und", "y", "e", "et", "и", "і", "та", "og", "och", "i", "ve", "و", "al", "др"}
)
#: 'Place: Publisher', and nothing that only looks like it ('ISSN: ', 'DOI: ', 'In: ', 'http:')
_IMPRINT_RE = re.compile(
    r"^\s*(?P<place>[^\W\d_][^:：\d/]{1,60}?)\s*[:：]\s*(?P<publisher>[^\W\d_].{1,90})$", re.S
)
_NOT_PLACE = re.compile(
    r"^(?:doi|issn|isbn|url|https?|in|en|em|dans|в|available|retrieved|доступ)\b", re.IGNORECASE
)
#: roles whose text may be, or may hold, an imprint pair (the detector types it as 'typed'; GB/T as a container)
_IMPRINT_ROLES = frozenset({"typed", "container", "publisher"})


def fold(s: str) -> str:
    out = [c for c in unicodedata.normalize("NFKC", s) if unicodedata.category(c) != "Cf"]
    return " ".join("".join(out).casefold().split())


def _han(tok: str) -> bool:
    return any("\u3400" <= c <= "\u9fff" for c in tok)


def is_author(subject: str, field_text: str) -> bool:
    """Is ``subject`` ONE name of the author field? Its words and initials are, in any order, a run of neighbouring
    tokens there; it holds a word (not initials alone), no digit, no joining word, and not two names."""
    s = fold(subject)
    if any(c.isdigit() for c in s) or re.search(r"[&;/、]", s):
        return False
    toks = _TOKEN_RE.findall(s)
    words = [t for t in toks if len(t) > 1]
    if not words or len(toks) > 5 or _JOINERS & set(words):
        return False
    if any(_han(t) for t in toks) and len(toks) != 1:
        return False
    # 'Velt, K., Doran, P.': a word again after an initial that followed a word is a second name
    shape = "".join("w" if len(t) > 1 else "i" for t in toks)
    if re.search(r"wi+w", shape):
        return False
    head = _TOKEN_RE.findall(fold(field_text))
    want, n = sorted(toks), len(toks)
    return any(sorted(head[k : k + n]) == want for k in range(len(head) - n + 1))


def imprint_parts(role: str, field_text: str) -> tuple[str, ...]:
    """The folded place and publisher of a field that is an imprint pair, or the publisher of a publisher slot."""
    if role not in _IMPRINT_ROLES:
        return ()
    text = field_text.strip().rstrip(".")
    m = _IMPRINT_RE.match(text)
    if m and not _NOT_PLACE.match(text):
        return fold(m["place"]), fold(m["publisher"].rstrip(" ."))
    return (fold(text),) if role == "publisher" else ()


def own_entry(title: str, opening: str) -> bool:
    """Is the entry this document's own citation: its title printed in the document's opening?"""
    t = fold(title).strip(" .\"'«»“”„")
    return len(t) >= (OWN_TITLE_MIN if not _han(t) else 6) and t in fold(opening)


def _inside(needle: str, hay: str) -> bool:
    return bool(re.search(rf"(?<![^\W_]){re.escape(needle)}(?![^\W_])", hay)) or (
        _han(needle) and needle in hay
    )


def describes(attribute: str) -> frozenset[str]:
    """The fields of a cited work the attribute names in listed words alone; empty when any other word stands in it."""
    toks = _TOKEN_RE.findall(catch_all_twin.fold(attribute))
    if not toks or not _ANY.issuperset(toks):
        return frozenset()
    return frozenset(k for k, words in WORDS.items() if not words.isdisjoint(toks))


def _values(scope: Any) -> list[str]:
    return [v for v in scope.values() if isinstance(v, str)] if isinstance(scope, Mapping) else []


def _alnum(s: str) -> str:
    return "".join(c for c in fold(s) if c.isalnum())


def _names_work(value: str, entry: str, titles: Iterable[str]) -> bool:
    """Does a scope value name what the entry prints outside its author field? Letters and digits only: the value stands
    in that text, or a title in the value."""
    v = _alnum(value)
    if len(v) < SCOPE_TITLE_MIN:
        return False
    return v in _alnum(entry) or any(
        len(t) >= SCOPE_TITLE_MIN and t in v for t in map(_alnum, titles)
    )


def misfiled(
    claim: Mapping[str, Any],
    entities: Iterable[Any],
    fields: Iterable[tuple[int, int, str]],
    anchor: tuple[int, int],
    end: int,
    text_of: Callable[[int, int], str],
) -> str | None:
    """:data:`AUTHOR` or :data:`IMPRINT` when the claim files a field of the cited work under that part of its entry,
    else None. ``fields`` are the entry's (canon start, end, role), ``end`` its last offset; ``text_of(a, b)`` reads the
    canon. The property's words are read first: most claims end there."""
    said = describes(str(claim.get("attribute_surface") or ""))
    if not said:
        return None
    subject = str(claim.get("entity_surface") or "")
    key = fold(subject).strip(" .")
    if not key:
        return None
    fields = list(fields)
    roles = {role for a, b, role in fields if a < anchor[1] and anchor[0] < b}
    if not roles or AUTHOR in roles:
        return None
    over = {TITLE: "title" in roles, DATE: "date" in roles}
    over[SOURCE] = not any(over.values())
    if not any(over[k] for k in said):
        return None
    parts = [(a, b, role, text_of(a, b)) for a, b, role in fields]
    if any(role == AUTHOR and is_author(subject, t) for _a, _b, role, t in parts):
        kind = AUTHOR
    elif any(key in imprint_parts(role, t) for _a, _b, role, t in parts):
        if any(imprint_parts(r, t) for a, b, r, t in parts if a < anchor[1] and anchor[0] < b):
            return None
        kind = IMPRINT
    else:
        return None
    titles = [t for _a, _b, role, t in parts if role == "title"]
    if any(_inside(key, fold(t)) for t in titles):
        return None
    scoped = _values(claim.get("scope"))
    if scoped:
        rest = text_of(max((b for _a, b, role, _t in parts if role == AUTHOR), default=0), end)
        if any(_names_work(v, rest, titles) for v in scoped):
            return None
    if any(
        isinstance(e, Mapping)
        and fold(str(e.get("surface") or "")).strip(" .") == key
        and e.get("coarse_type") in ("document", "standard")
        for e in entities
    ):
        return None
    return kind
