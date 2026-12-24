"""HARD COUNTER-EVIDENCE AS PURE RULES (lane L3b; DESIGN-KG r1.6 1.5.4; R-147-36; INV.04): each rule reads the stored rows
of two things (:class:`~km.graph.link.vetoes.stored.StoredPair`) and answers its rule id or ``None``. No I/O, no model,
the same answer whichever side is given first.

ASK ONE ABOUT ANY TWO ROWS: ``RULES["v_year"](pair, levers)``; the sides may be two entities, an entity and
:func:`~km.graph.link.vetoes.stored.surface_thing`, or two mentions, of one entity too
(:func:`~km.graph.link.vetoes.stored.load_mention_pair`). No candidate row has to exist and no cell has to be on (``v_cell``
is the one rule that reads a cell's mode).

Two rules are NOT vetoes of 1.5.4 and are in ``RULES`` beside them:

* ``fence`` — the successor of the Han / Arabic-script fence (1.5.6a (iv), 1.5.6c (2) g2; R-147-130, which replaced
  R-143-104): which CELL a name in one of the two scripts may be decided in. km.graph.contract.vocab.VETOES has no id for
  it: to the decision plane a fenced pair is a pair WITH NO CELL, so :func:`km.graph.link.vetoes.run_vetoes` reports it
  as 'v_cell' (counted, no decision row, never a recorded DIFFERENT);
* ``bind_cell`` — the cell-scoped hard-identifier bind (1.5.2 r1.6; the review's text 5.6): resolve and relate bind a
  surface by an allowlisted identifier only inside ONE entity cell. The rule speaks where such a bind is stopped; the
  pair is then handed over under its cross cell, or counted where it has none (:func:`km.graph.contract.cells.merge_cell_of`).

FAILURE DIRECTION: a rule that fires keeps two things apart (a split); where the stored rows cannot say, a rule does not
fire, because the pair then goes to the decision, whose default is apart too.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from types import MappingProxyType
from typing import Final

from km.claims.decide import (
    _YEAR_RE,
    designator_veto_reason,
    is_known_form,
    member_of_parent_reason,
    year_tokens,
)
from km.claims.hardid import (
    HARD_BINDING_KINDS,
    filter_binding_identifiers,
    harvest_binding_identifiers,
    harvest_identifiers,
    normalize_identifier,
)
from km.claims.jalali import PERSIAN_MONTHS
from km.common.lang import Script, dominant_script, script_of
from km.graph.contract.cells import merge_cell_of
from km.graph.contract.distinct import DistinctHit, link_blocks
from km.graph.contract.levers import GraphLevers
from km.graph.link.vetoes.stored import Name, RelationBetween, StoredPair, Thing
from km.graph.subjects.road import sides_conflict

__all__ = [
    "BIND_RULE",
    "DOCUMENT_TYPES",
    "FENCE_RULE",
    "FENCE_CELLS",
    "PART_PREDICATES",
    "RULES",
    "Rule",
    "blocking_hits",
    "speaking_relations",
]

Rule = Callable[[StoredPair, GraphLevers], str | None]

FENCE_RULE: Final = "fence"
BIND_RULE: Final = "bind_cell"

#: THE FENCE: for each fenced script, (the cell INSIDE its language, the one test-only cross cell). By CELL, never by
#: script: 'ar' shares fa's script and 'ja' (cell 'other') holds Han, and neither is here.
FENCE_CELLS: Final[Mapping[Script, tuple[str, str]]] = MappingProxyType(
    {Script.HAN: ("zh", "x_zh"), Script.ARABIC: ("fa", "x_fa")}
)
#: V-PART (1.5.4; X-2). Two of the five closed predicates of km.claims.relate.VALID_PREDICATES.
PART_PREDICATES: Final = frozenset({"part_of", "instance_of"})
#: V-DOC (1.5.4; X-3): the extraction types of a thing that is itself a text.
DOCUMENT_TYPES: Final = frozenset({"document", "standard"})


# ------------------------------------------------------------------------------------------------ the cell and the fence


def v_cell(pair: StoredPair, levers: GraphLevers) -> str | None:
    """The pair has no merge cell, or its cell is off (not even shadow)."""
    cell = merge_cell_of(pair.a.language, pair.b.language)
    return "v_cell" if cell is None or levers.merge_cells[cell].mode == "off" else None


def _scripts(thing: Thing) -> frozenset[Script]:
    """Every script any LETTER of any of its names belongs to (one letter is enough: fail closed, as R-143-104's fence)."""
    return frozenset(script_of(ch) for f in thing.forms for ch in f if ch.isalpha())


def fence(pair: StoredPair, levers: GraphLevers) -> str | None:
    """A name in Han or in Arabic script is decided only in the cells :data:`FENCE_CELLS` gives its script:

    * on BOTH sides: only inside its language (1.5.6a (iv));
    * on ONE side: inside its language, whatever the other name is written in but a third script (R-147-130 (2): "the
      fence lifts for pairs inside Chinese and inside Farsi", never by script), or in the cross cell with English, where
      the other side must have a Latin-script name (1.5.6c g2).

    Every other cell refuses it, switched on or not. ``levers`` is not read."""
    cell = merge_cell_of(pair.a.language, pair.b.language)
    sides = (_scripts(pair.a), _scripts(pair.b))
    for script, (inside, cross) in FENCE_CELLS.items():
        having = [script in s for s in sides]
        if not any(having):
            continue
        others = (sides[0] | sides[1]) - {script, Script.LATIN, Script.OTHER}
        if cell == inside and not others:
            continue
        if cell == cross and not all(having) and not others:
            other = sides[having.index(False)]
            if Script.LATIN in other:
                continue
        return FENCE_RULE
    return None


# ------------------------------------------------------------------------------------------------ what the rows are today


def v_hold(pair: StoredPair, levers: GraphLevers) -> str | None:
    """A side is no entity to join: a holder (H-5), a retired row (which obeys H-2 .. H-5 too), a row gone or merged away,
    or a term while [graph].terms is not "entity"."""
    for t in (pair.a, pair.b):
        if not t.live or t.standing in ("holder", "retired"):
            return "v_hold"
        if t.standing == "term" and levers.terms != "entity":
            return "v_hold"
    return None


# ------------------------------------------------------------------------------------------------------ recorded decisions


def _year_ground_gone(pair: StoredPair, h: DistinctHit) -> bool:
    """OI-1362: a DIFFERENT that V-YEAR recorded between two names of which one carries no year, or V-DESIG between two of
    which one alone carries a Solar Hijri year (it read that year as a designator)."""
    found = None if h.decision_id is None or h.by_person else pair.by_name.get(h.decision_id)
    if found is None:
        return False
    veto, *names = found
    if veto == "v_year":
        return not all(any(_years_of([n], _SOLAR_YEAR)) for n in names)
    return len({bool(_years_of([n], _SOLAR_YEAR)[1]) for n in names}) == 2


def blocking_hits(pair: StoredPair, levers: GraphLevers) -> tuple[DistinctHit, ...]:
    """The recorded DIFFERENTs that block this pair: km.graph.contract.distinct.link_blocks IS the rule. A surface or a
    mention is no entity, so no machine decision can name it: only a person's row, or one of two unequal keys, binds by
    the name alone.

    [graph.link].year = "both": what code recorded on a year in ONE name binds no more, so that a store linked before the
    change is read by the rule of today (R-147-279); V-DESIG and V-YEAR still read the two things as they stand."""
    hits = pair.hits
    if levers.link_year == "both":
        hits = tuple(h for h in hits if not _year_ground_gone(pair, h))
    if not hits:
        return ()
    a, b = pair.a.entity_id, pair.b.entity_id
    if a is None or b is None:
        return tuple(h for h in hits if h.by_person or not h.same_key)
    return link_blocks(hits, a, b, pair.decided)


def v_human(pair: StoredPair, levers: GraphLevers) -> str | None:
    """A PERSON's recorded decision stands between them (INV.03; R-147-120)."""
    return "v_human" if any(h.by_person for h in blocking_hits(pair, levers)) else None


def v_diff(pair: StoredPair, levers: GraphLevers) -> str | None:
    """A machine's recorded DIFFERENT stands between a member of one side and a member of the other."""
    return "v_diff" if any(not h.by_person for h in blocking_hits(pair, levers)) else None


# ----------------------------------------------------------------------------------------------------- the code evidence


def _identifier_key(kind: str, value: str) -> str:
    """One spelling of a standard's number: spacing, 'ISO/IEC' beside 'ISO', 'IEEE Std' beside 'IEEE' and the edition's
    ':' beside '-' are ways of writing it, not different values."""
    v = normalize_identifier(value).replace(" ", "").replace(":", "-")
    if kind == "iso":
        v = v.replace("ISO/IEC", "ISO")
    return v.replace("IEEESTD", "IEEE")


def _carried(thing: Thing, kind: str) -> frozenset[str]:
    """The values of ``kind`` its NAMES carry. Not the stored map: that also holds identifiers met in a quote, which say
    what the quote cites, not what the thing is (km.claims.hardid, session 16b)."""
    return frozenset(
        _identifier_key(kind, v)
        for f in thing.forms
        for v in harvest_binding_identifiers(f).get(kind, ())
    )


def v_id(pair: StoredPair, levers: GraphLevers) -> str | None:
    """Both sides carry a hard identifier of one kind and no value of it is shared."""
    for kind in sorted(HARD_BINDING_KINDS):
        va, vb = _carried(pair.a, kind), _carried(pair.b, kind)
        if va and vb and va.isdisjoint(vb):
            return "v_id"
    return None


_WORD = re.compile(r"\w+", re.UNICODE)
_ROMAN = re.compile(r"(?=[ivx])(x{0,3})(ix|iv|v?i{0,3})")


def _successor(f: str, g: str) -> bool:
    """One token differs and both are a Roman numeral, or both a single letter (II beside III, type A beside type B): a
    designator with no digit, which decide.py's rule does not read (km.claims.one_char_guard 'successor_designator',
    R-142-171)."""
    tf, tg = _WORD.findall(f.casefold()), _WORD.findall(g.casefold())
    if len(tf) != len(tg) or len(tf) < 2:
        return False
    diff = [(x, y) for x, y in zip(tf, tg, strict=True) if x != y]
    if len(diff) != 1:
        return False
    x, y = diff[0]
    if _ROMAN.fullmatch(x) and _ROMAN.fullmatch(y):
        return True
    one_letter = len(x) == len(y) == 1 and x.isalpha() and y.isalpha()
    return one_letter and script_of(x) is script_of(y) and script_of(x) is not Script.HAN


_HAN_NUMBER = re.compile(r"[〇零○一二两三四五六七八九十百千]+")
#: In a name compared with one of another script a Han numeral is read only where it counts: 第三, 三号; not 三 in 三星.
_HAN_COUNTED = re.compile(
    r"(?<=第)[〇零○一二两三四五六七八九十百千]+|[〇零○一二两三四五六七八九十百千]+(?=[号期代届次版])"
)
_HAN_UNIT: Final = {"十": 10, "百": 100, "千": 1000}
#: A run of digits, or a run of letters: 'NK880' is (nk, 880), '第12号' is (第, 12, 号).
_PIECE = re.compile(r"\d+|[^\W\d_]+", re.UNICODE)


def _han_value(run: str) -> str:
    """The value of a run of Han numerals: 十一 = 11, 二〇一九 = 2019."""
    if not any(ch in _HAN_UNIT for ch in run):
        return "".join(_HAN_DIGIT[ch] for ch in run)
    total = held = 0
    for ch in run:
        if ch in _HAN_UNIT:
            total, held = total + (held or 1) * _HAN_UNIT[ch], 0
        else:
            held = int(_HAN_DIGIT[ch])
    return str(total + held)


def _pieces(form: str) -> list[str]:
    """The name's runs of letters and of digits, case and the writing of digits folded; in a Han name the Han numerals
    are digits too."""
    s = _ascii_digits(form).casefold()
    if dominant_script(form)[0] is Script.HAN:
        s = _HAN_NUMBER.sub(lambda m: f" {_han_value(m.group())} ", s)
    return _PIECE.findall(s)


def _one_number(x: str, y: str) -> bool:
    """Two ways of writing one number: leading zeros; a year and its last two digits (2019, 19); a Solar Hijri year and one of
    the two Gregorian years it lies in."""
    a, b = sorted((int(x), int(y)))
    if a == b:
        return True
    if 1800 <= b < 2100:
        return (a < 100 and b % 100 == a) or (1200 <= a < 1500 and b - a in (621, 622))
    return False


def _numbers_apart(f: str, g: str) -> str | None:
    """X-4 at any distance (9 beside 10, 101 beside 214, 'article 55' beside 'article 592'): the two names are one word for
    word and differ in their NUMBERS alone; 'year' where every number that differs is a year on both sides; 'one' where no
    number differs, only its writing (二号 beside 2号), which is no difference at all. decide.py's token rule reads a difference of ONE character or a suffix: enough behind a similarity band, not for a pair that a
    generator proposes at 0.5 or by its description."""
    pf, pg = _pieces(f), _pieces(g)
    if len(pf) != len(pg):
        return None
    diff = [(x, y) for x, y in zip(pf, pg, strict=True) if x != y]
    if not all(x.isdigit() and y.isdigit() for x, y in diff):
        return None
    diff = [d for d in diff if not _one_number(*d)]
    if not diff:
        return "one"
    return "year" if all(year_tokens(x) and year_tokens(y) for x, y in diff) else "number"


def _numbers(form: str, group: str = r"\s+") -> list[str]:
    """The numbers of a name that are no year, each also as one number where it is written in groups (50 011)."""
    s = _ascii_digits(form)
    joined = re.sub(rf"(?<=\d){group}(?=\d)", "", s)
    found = re.findall(r"\d+", s) + re.findall(r"\d+", joined)
    found += [_han_value(m) for m in _HAN_COUNTED.findall(form)]
    return [n for n in found if not year_tokens(n)]


def _no_number_shared(nf: list[str], ng: list[str]) -> bool:
    """Each has a number, and no number of one is a number of the other."""
    return bool(nf and ng) and not any(_one_number(x, y) for x in nf for y in ng)


def _numbers_apart_across(f: str, g: str) -> bool:
    """The same class where the words cannot be compared, the two names being in two scripts: each carries a number that is
    no year, and no number of one is a number of the other."""
    sf, sg = dominant_script(f)[0], dominant_script(g)[0]
    if sf is sg or Script.OTHER in (sf, sg):
        return False

    return _no_number_shared(_numbers(f), _numbers(g))


def _new_forms(pair: StoredPair) -> tuple[list[str], list[str]]:
    """The forms of each side the other does not have already: a name met again is no new claim that the two are one. The
    writing of digits (Persian, full-width) and compatibility letters are folded first: the name key folds the latter, and
    a rule must not tell two spellings of one key apart."""
    fa, fb = (
        tuple(dict.fromkeys(_ascii_digits(unicodedata.normalize("NFKC", f)) for f in t.forms))
        for t in (pair.a, pair.b)
    )
    return [f for f in fa if not is_known_form(f, fb)], [g for g in fb if not is_known_form(g, fa)]


def _parts(thing: Thing) -> frozenset[str]:
    """Its part numbers: those its names carry and the stored ones (a SURFACE_ONLY kind: never harvested from a quote)."""
    named = {v for f in thing.forms for v in harvest_identifiers(f, "").get("part_no", ())}
    stored = {normalize_identifier(v) for v in thing.identifiers.get("part_no", ())}
    return frozenset(named | stored)


def _cyrillic(values: Iterable[str]) -> bool:
    return any(script_of(ch) is Script.CYRILLIC for v in values for ch in v if ch.isalpha())


def v_desig(pair: StoredPair, levers: GraphLevers) -> str | None:
    """Two designations that differ in a designator token (X-4): decide.py's token rule, the owner's member-of-parent rule
    (R-122-18, R-126-5), the successor class and two names that differ in their numbers alone, over every form of one side
    against every form of the other, but for a form the other side has already; then the part numbers of the two whole
    things.

    [graph.link].year = "both" (OI-1362): V-YEAR no longer stands behind this rule where ONE of two names carries a year
    (Gregorian, or Solar Hijri in a Farsi name), so the rest of the two names is read without that year ("Boeing 737"
    beside "2017 Boeing 747"), and two such names whose other numbers have none in common (a day and a month aside) are
    two designations, whatever their words ("ISO/IEC 27562" beside "ISO/IEC TR 27563:2023"). A Solar Hijri year beside a Gregorian one is read as
    the year it begins in."""
    new_a, new_b = _new_forms(pair)
    both = levers.link_year == "both"
    solar = _solar_forms(pair) if both else frozenset()
    for f0 in new_a:
        for g0 in new_b:
            f, g = f0, g0
            one_dated = both and _dated(f, solar) != _dated(g, solar)
            if one_dated:
                f, g = _undated(f, f in solar), _undated(g, g in solar)
            elif (f in solar) != (g in solar):
                f, g = (_gregorian(x) if x in solar else x for x in (f, g))
            numbers = _numbers_apart(f, g)
            if numbers == "one":
                continue
            if (
                numbers == "number"
                or designator_veto_reason(f, [g]) is not None
                or member_of_parent_reason(f, [g]) is not None
                or _successor(f, g)
                or _numbers_apart_across(f, g)
                or (one_dated and _other_numbers_apart(f0, g0, solar))
            ):
                return "v_desig"
    pa, pb = _parts(pair.a), _parts(pair.b)
    if pa and pb and pa.isdisjoint(pb) and _cyrillic(pa) == _cyrillic(pb):
        return "v_desig"
    return None


_HAN_DIGIT: Final = dict(zip("〇零○一二两三四五六七八九", "0001223456789", strict=True))
_HAN_DIGITS: Final = str.maketrans(_HAN_DIGIT)
_HAN_YEAR = re.compile(r"[〇零○一二三四五六七八九]{4}(?=年)")
_JALALI_YEAR = re.compile(r"(?<!\d)(1[234]\d{2})(?!\d)")
#: The same while [graph.link].year is "both": up to about the present, 1419 (2040). A notice number 1483 is no year.
_SOLAR_YEAR = re.compile(r"(?<!\d)(1[23]\d{2}|14[01]\d)(?!\d)")
#: The month names of the languages the link cells decide in, as a date writes them.
_MONTH: Final = "|".join(
    (
        "january february march april may june july august september october november december"
        " января февраля марта апреля мая июня июля августа сентября октября ноября декабря"
        " enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre"
        " janeiro fevereiro março abril maio junho julho setembro outubro novembro dezembro"
        " januar februar märz mai juni juli oktober dezember"
        " janvier février mars avril juin juillet août septembre octobre décembre"
        " gennaio febbraio aprile maggio giugno luglio settembre ottobre dicembre"
    ).split()
    + list(PERSIAN_MONTHS)
)
_DAY: Final = r"(?:0?[1-9]|[12]\d|3[01])"
_MONTH_NO: Final = r"(?:0?[1-9]|1[0-2])"
_FULL_YEAR: Final = r"(?:1[2-489]\d{2}|20\d{2})"
#: A written date in a name, with its year or without: 24.07.2000, 24.07.00, 1396/05/12, 2014年5月12日, '7 May', 'May 7'.
_WRITTEN_DATE = re.compile(
    rf"(?<![\d./-]){_DAY}[./-]{_MONTH_NO}[./-](?:{_FULL_YEAR}|\d{{2}})(?!\d)"
    rf"|(?<!\d){_FULL_YEAR}[./-]{_MONTH_NO}[./-]{_DAY}(?!\d)"
    rf"|(?<!\d)(?:{_FULL_YEAR}年)?{_MONTH_NO}月(?:{_DAY}日)?"
    rf"|(?<!\d){_DAY}\.?(?:st|nd|rd|th|er|o|º)?\s+(?:de\s+|of\s+)?(?:{_MONTH})(?!\w)"
    rf"|(?<!\w)(?:{_MONTH})\s+{_DAY}(?:st|nd|rd|th)?(?!\d)",
    re.IGNORECASE,
)


def _ascii_digits(s: str) -> str:
    """Every decimal digit (Persian, Arabic, full-width ...) as ASCII, a four-character Han year too."""
    s = _HAN_YEAR.sub(lambda m: m.group().translate(_HAN_DIGITS), s)
    return "".join(str(unicodedata.decimal(ch)) if ch.isdecimal() else ch for ch in s)


def _solar_forms(pair: StoredPair) -> frozenset[str]:
    """The Farsi names of both sides that carry a Solar Hijri year, as :func:`_new_forms` writes them."""
    names = [n for t in (pair.a, pair.b) for n in t.names if n.language == "fa"]
    forms = {_ascii_digits(unicodedata.normalize("NFKC", n.text)) for n in names}
    return frozenset(f for f in forms if _SOLAR_YEAR.search(f))


def _dated(form: str, solar: frozenset[str]) -> bool:
    return bool(year_tokens(form)) or form in solar


def _undated(form: str, solar: bool) -> str:
    """The name without its years; the name itself where nothing else is in it."""
    s = _YEAR_RE.sub(" ", form)
    if solar:
        s = _SOLAR_YEAR.sub(" ", s)
    return s if any(ch.isalnum() for ch in s) else form


def _other_numbers_apart(f: str, g: str, solar: frozenset[str]) -> bool:
    """Two names of which one carries a year: each has another number and they share none. Asked with the day and the month
    of a written date among the numbers, and again without them: the 24 of a date is not the number of the order it dates,
    and must not be what the two have in common."""
    names = [(x, x in solar) for x in (f, g)]
    whole = [_undated(x, sun) for x, sun in names]
    dateless = [_undated(_WRITTEN_DATE.sub(" ", x), sun) for x, sun in names]
    return any(
        _no_number_shared(*(_numbers(x, r"[\s.,]+") for x in pair)) for pair in (whole, dateless)
    )


def _gregorian(form: str) -> str:
    return _SOLAR_YEAR.sub(lambda m: str(int(m.group()) + 621), form)


def _years_of(
    names: Iterable[Name], solar: re.Pattern[str] = _JALALI_YEAR
) -> tuple[frozenset[int], frozenset[int]]:
    """(Gregorian years, Solar Hijri years) of these names. A Solar Hijri year is read in a Farsi name only."""
    gregorian: set[int] = set()
    jalali: set[int] = set()
    for n in names:
        s = _ascii_digits(n.text)
        gregorian.update(int(y) for y in year_tokens(s))
        if n.language == "fa":
            jalali.update(int(y) for y in solar.findall(s))
    return frozenset(gregorian), frozenset(jalali)


def _known_whole(x: Thing, y: Thing) -> bool:
    forms = x.forms
    return bool(forms) and all(is_known_form(f, y.forms) for f in forms)


def v_year(pair: StoredPair, levers: GraphLevers) -> str | None:
    """Dated names (recurring events, editions): no year in common, exactly one side dated, or two names that differ in their
    years alone (the 2019-2020 season beside the 2020-2021 one shares a year and is another). A Solar Hijri year agrees
    with the two Gregorian years it lies in. Not asked where every name of one side is a name of the other.

    [graph.link].year = "both" (OI-1362): a year in ONE side's names alone is no ground. "2017 Pohang earthquake" beside
    "Pohang earthquake" may be one event, "Annual Report 2024" beside "Annual Report" is an edition and its series, and
    the names do not say which: the model does, from the passages. A date that stands only in a passage is the model's to
    read too; this rule reads names. Once a whole carries a year, every other year is vetoed against it, so an undated
    name is joined to one dated thing at most."""
    a, b = pair.a, pair.b
    if not a.forms or not b.forms or _known_whole(a, b) or _known_whole(b, a):
        return None
    solar = _SOLAR_YEAR if levers.link_year == "both" else _JALALI_YEAR
    (ga, ja), (gb, jb) = _years_of(a.names, solar), _years_of(b.names, solar)
    dated = [bool(ga or ja), bool(gb or jb)]
    if not any(dated) or (levers.link_year == "both" and not all(dated)):
        return None
    new_a, new_b = _new_forms(pair)
    if any(_numbers_apart(f, g) == "year" for f in new_a for g in new_b):
        return "v_year"
    if ga & gb or ja & jb:
        return None
    if any(j + d in g for js, g in ((ja, gb), (jb, ga)) for j in js for d in (621, 622)):
        return None
    return "v_year"


def speaking_relations(pair: StoredPair, veto: str) -> tuple[RelationBetween, ...]:
    """The relations V-PART or V-DOC rests on."""
    if veto == "v_part":
        return tuple(r for r in pair.relations if r.predicate in PART_PREDICATES)
    is_text = [bool(t.types & DOCUMENT_TYPES) for t in (pair.a, pair.b)]
    return pair.relations if veto == "v_doc" and is_text[0] != is_text[1] else ()


def v_part(pair: StoredPair, levers: GraphLevers) -> str | None:
    """A whole and its part, a class and its member (X-2): a stated part_of or instance_of, either way round."""
    return "v_part" if speaking_relations(pair, "v_part") else None


def v_doc(pair: StoredPair, levers: GraphLevers) -> str | None:
    """A thing and the text about it (X-3): one side is typed document or standard, the other never is, and a relation is
    stated between them. Any of the five closed predicates, either way round: none of them says "is about".

    OI-1301 (D-3189; REVIEW-typesplit M1): A PERSON AND A TEXT ARE NEVER ONE THING, so it speaks with no relation too
    where one side's types are a person's and the other's a text's (km.graph.subjects.road SIDES): the split resolve and
    relate make is never undone by a link decision, whichever generator proposed the pair. A side typed both ways, on no
    side or untyped does not speak (the decision weighs it, as before)."""
    if speaking_relations(pair, "v_doc"):
        return "v_doc"
    return "v_doc" if sides_conflict(pair.a.types, pair.b.types) else None


# ------------------------------------------------------------------------------------- the cell-scoped hard-identifier bind


def bind_cell(pair: StoredPair, levers: GraphLevers) -> str | None:
    """The hard-identifier bind of resolve and relate stays inside ONE entity cell (1.5.2 r1.6): it speaks where the two
    share an allowlisted identifier (the surface's own, as hard_id_match reads it) and are of two languages, so that the
    bind would join two cells by code. Two languages of one pooled cell are two (R-147-46 row 2: the pooled cell is for
    SAME-language pairs). ``levers`` is not read: what code may bind does not depend on a mode."""
    if pair.a.language == pair.b.language:
        return None

    def bindable(t: Thing) -> set[tuple[str, str]]:
        own = {
            (k, v) for f in t.forms for k, vs in harvest_binding_identifiers(f).items() for v in vs
        }
        if t.entity_id is None:
            return own  # a surface binds by what it carries itself, never by a quote
        stored = filter_binding_identifiers({k: list(v) for k, v in t.identifiers.items()})
        return own | {(k, v) for k, vs in stored.items() for v in vs}

    return BIND_RULE if bindable(pair.a) & bindable(pair.b) else None


#: Every rule by its id: the nine vetoes of 1.5.4 (km.graph.contract.vocab.VETOES), the fence and the bind.
RULES: Final[Mapping[str, Rule]] = MappingProxyType(
    {
        "v_cell": v_cell,
        "v_hold": v_hold,
        "v_human": v_human,
        "v_diff": v_diff,
        "v_id": v_id,
        "v_desig": v_desig,
        "v_year": v_year,
        "v_part": v_part,
        "v_doc": v_doc,
        FENCE_RULE: fence,
        BIND_RULE: bind_cell,
    }
)
