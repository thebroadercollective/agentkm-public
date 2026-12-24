"""The non-model guards of the property-key study (PLAN-ATTRNAMES-BUILD-r1.1 S1) and three report-only signals.

A guard can only BLOCK a link (INV.04: split over merge). Each row-local guard returns one of three facts for a
pair of names or sides:
    True    it vetoes the pair
    False   it compared something and found no reason to block
    None    it had NOTHING TO COMPARE (the pass counts the accepts for which every guard says None)
G1 value type, G2 dimension, G3 numerals and designators, G4 qualifier words and G6 value conflict are here. G5
(witnessed distinct), G7 (one key only) and G8 (attractor cap) depend on other rows and live in
:mod:`attrkey.methods`. G9 (blast radius) belongs to the plane that applies links, not to this study.

NEW CODE of this kit (the plan's facts F5; probes p20 and rv2 showed the store's own tokenisers do not cross
scripts): :func:`fold` (one fold for every script: full-width forms, Persian and Arabic-Indic digits, Arabic and
Persian letter variants, zero-width joiners, case, spacing), the Han numeral reader, the number words, the
qualifier word list. The lists are CLOSED and versioned: :data:`WORDLIST_SHA` goes into every record and stamp, and
a guard is blind to any word that is not on its list. A wrongly vetoed pair costs yield, never safety; the tuning
round's guard check measures how often that happens.

Reused (REV.03): ``km.common.fa_fold`` (the Arabic-script fold), ``km.claims.attribute_merge`` (the numeric token
reader and the name tokeniser, applied AFTER the fold).
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence

from km.claims.attribute_merge import name_tokens, numeric_token_sequence
from km.claims.si_units import si_recompute
from km.common import fa_fold

_DELTA = fa_fold.Delta(zwnj="delete", drop_whitespace=False, digit_fold=True, casefold=True)
_DELTA_CASED = fa_fold.Delta(zwnj="delete", drop_whitespace=False, digit_fold=True, casefold=False)
_SPACE_RE = re.compile(r"[\s_]+")


def _fold(name: str, delta: fa_fold.Delta) -> str:
    # U+FEFF (a stray byte-order mark) and U+00AD (a soft hyphen) are invisible and carry no meaning in a name
    text = unicodedata.normalize("NFKC", name or "").replace("\ufeff", "").replace("\u00ad", "")
    # any Unicode decimal digit the Arabic-script fold does not know (it knows Persian and Arabic-Indic)
    text = "".join(
        str(unicodedata.digit(c)) if c.isdigit() and not c.isascii() and _is_decimal(c) else c
        for c in text
    )
    view, _ = fa_fold.fold_view(text, delta)
    return _SPACE_RE.sub(" ", view).strip()


def _is_decimal(ch: str) -> bool:
    return unicodedata.decimal(ch, None) is not None


def fold(name: str) -> str:
    """The comparison form of a name: two names that differ only in case, spacing, underscores, zero-width
    joiners, Arabic / Persian letter variants, digit shapes or full-width forms fold to the same string (the
    card's C1 audit)."""
    return _fold(name, _DELTA)


def fold_cased(name: str) -> str:
    """As :func:`fold` with the case kept (a designator is an UPPERCASE letter)."""
    return _fold(name, _DELTA_CASED)


# ------------------------------------------------------------------------------------------------ the word lists
#: Han numeral characters and their values
_HAN_DIGIT = {
    "〇": 0,
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_HAN_UNIT = {"十": 10, "百": 100, "千": 1000, "万": 10000}
#: a single Han numeral character is read as a numeral only before one of these (a measure or designator word) or
#: after 第; alone it is usually part of a word (一般, 统一, 一致)
_HAN_FOLLOW = "级次类相期段档路台号型组区层项阶代种线轴缸回道排列批"
_HAN_RUN_RE = re.compile("[" + "".join(_HAN_DIGIT) + "".join(_HAN_UNIT) + "]+")

#: number words, per language: (number, pattern on the folded name). Closed; "second" is left out on purpose in
#: English when it is a unit (see :func:`numerals`).
NUMBER_WORDS: Mapping[str, Sequence[tuple[int, str]]] = {
    "en": (
        (1, r"\b(?:first|primary|one)\b"),
        (2, r"\b(?:secondary|two)\b|(?<!per )(?<!/ )(?<!/)\bsecond\b"),
        (3, r"\b(?:third|tertiary|three)\b"),
        (4, r"\b(?:fourth|four)\b"),
        (5, r"\b(?:fifth|five)\b"),
    ),
    "ru": (
        (1, r"\bперв(?:ый|ая|ое|ого|ой|ом|ые|ых|ичн\w*)\b|\bодин\b|\bодна\b|\bодно\b"),
        (2, r"\bвтор(?:ой|ая|ое|ого|ом|ые|ых|ичн\w*)\b|\bдва\b|\bдве\b"),
        (3, r"\bтрет(?:ий|ья|ье|ьего|ьей|ичн\w*)\b|\bтри\b"),
        (4, r"\bчетв[её]рт(?:ый|ая|ое|ого|ой)\b|\bчетыре\b"),
        (5, r"\bпят(?:ый|ая|ое|ого|ой)\b|\bпять\b"),
    ),
    "fa": (
        (1, r"(?<!\w)(?:اول|یکم|نخست|یک)(?!\w)"),
        (2, r"(?<!\w)(?:دوم|ثانویه|دو)(?!\w)"),
        (3, r"(?<!\w)(?:سوم|ثالثیه|سه)(?!\w)"),
        (4, r"(?<!\w)(?:چهارم|چهار)(?!\w)"),
        (5, r"(?<!\w)(?:پنجم|پنج)(?!\w)"),
    ),
}

#: qualifier classes: a class holds the words of every language that translate each other. Where one language
#: uses one word for two English ones (Russian "номинальный" for nominal and rated) they are ONE class, or the
#: guard would veto every correct pair of that kind. Every entry is a pattern searched in the FOLDED name; a zh
#: entry has no word boundary (Han text has none), so it names whole words and excludes known compounds.
#: KNOWN LIMITS, kept on the split side: Persian "اولیه" is read as "initial" (never as "primary"), so a Persian
#: "primary" against an English "primary" is vetoed by G3; a qualifier written as a noun ("дата начала" for "start
#: date") is on the list in neither language.
_FA = r"(?<!\w)(?:%s)(?!\w)"
QUALIFIERS: Mapping[str, Mapping[str, str]] = {
    "maximum": {
        "en": r"\b(?:max|maximum|maximal|highest)\b",
        "ru": r"\b(?:макс|максимальн\w*|наибольш\w*)\b",
        "fa": _FA % "حداکثر|بیشینه|ماکزیمم|بیشترین",
        "zh": "最大|最高",
    },
    "minimum": {
        "en": r"(?<!/)(?<!per )\bmin\b|\b(?:minimum|minimal|lowest)\b",
        "ru": r"(?<!/)\bмин\b|\b(?:минимальн\w*|наименьш\w*)\b",
        "fa": _FA % "حداقل|کمینه|مینیمم|کمترین",
        "zh": "最小|最低",
    },
    "nominal_rated": {
        "en": r"\b(?:nom|nominal|rated|rating)\b",
        "ru": r"\b(?:номинальн\w*|паспортн\w*)\b",
        "fa": _FA % "نامی|اسمی|نرمال",
        "zh": "额定|标称|公称",
    },
    "working": {
        "en": r"\b(?:working|operating|operational)\b",
        "ru": r"\b(?:рабоч\w*|эксплуатационн\w*)\b",
        "fa": _FA % "کاری|عملیاتی|بهرهبرداری",
        "zh": "工作|运行|操作",
    },
    "average": {
        "en": r"\b(?:avg|average|mean)\b",
        "ru": r"\b(?:средн\w*)\b",
        "fa": _FA % "میانگین|متوسط",
        "zh": "平均",
    },
    "total": {
        "en": r"\b(?:total|overall)\b",
        "ru": r"\b(?:общ\w*|суммарн\w*|итогов\w*)\b",
        "fa": _FA % "کل|مجموع|کلی",
        "zh": "总(?!成)|合计",
    },
    "net": {"en": r"\bnet\b", "ru": r"\b(?:нетто|чист\w*)\b", "fa": _FA % "خالص", "zh": "净(?!化)"},
    "gross": {
        "en": r"\bgross\b",
        "ru": r"\b(?:брутто|валов\w*)\b",
        "fa": _FA % "ناخالص",
        "zh": "毛重|毛利|毛额",
    },
    "inlet": {
        "en": r"\b(?:inlet|intake|input|suction)\b",
        "ru": r"\b(?:входн\w*|на входе|впускн\w*|всасыван\w*)\b",
        "fa": _FA % "ورودی|مکش",
        "zh": "进口|入口|进气|输入|吸入",
    },
    "outlet": {
        "en": r"\b(?:outlet|output|discharge|exhaust)\b",
        "ru": r"\b(?:выходн\w*|на выходе|выпускн\w*|нагнетан\w*)\b",
        "fa": _FA % "خروجی|دهش",
        "zh": "出口|排气|输出|排出",
    },
    "upper": {
        "en": r"\bupper\b",
        "ru": r"\b(?:верхн\w*)\b",
        "fa": _FA % "بالایی|فوقانی",
        "zh": "上限|上部|上端|上层",
    },
    "lower": {
        "en": r"\blower\b",
        "ru": r"\b(?:нижн\w*)\b",
        "fa": _FA % "پایینی|تحتانی",
        "zh": "下限|下部|下端|下层",
    },
    "initial": {
        "en": r"\binitial\b",
        "ru": r"\b(?:начальн\w*|исходн\w*)\b",
        "fa": _FA % "اولیه|ابتدایی|آغازین",
        "zh": "初始|起始|初期",
    },
    "final": {
        "en": r"\bfinal\b",
        "ru": r"\b(?:конечн\w*)\b",
        "fa": _FA % "نهایی|پایانی",
        "zh": "最终|终值|终期",
    },
    "design": {
        "en": r"\b(?:design|designed)\b",
        "ru": r"\b(?:расч[её]тн\w*|проект\w*)\b",
        "fa": _FA % "طراحی",
        "zh": "设计",
    },
    "test": {
        "en": r"\b(?:test|testing|proof)\b",
        "ru": r"\b(?:испытан\w*|испытательн\w*|пробн\w*)\b",
        "fa": _FA % "آزمون|آزمایش|تست",
        "zh": "试验|测试",
    },
    "allowable": {
        "en": r"\b(?:allowable|allowed|permissible|permitted|admissible)\b",
        "ru": r"\b(?:допустим\w*|допускаем\w*)\b",
        "fa": _FA % "مجاز",
        "zh": "允许|许用|容许",
    },
    "peak": {"en": r"\bpeak\b", "ru": r"\b(?:пиков\w*)\b", "fa": _FA % "پیک|اوج", "zh": "峰值"},
}

WORDLIST_VERSION = "attrkey-words-1"
WORDLIST_SHA = hashlib.sha256(
    json.dumps(
        {
            "version": WORDLIST_VERSION,
            "qualifiers": QUALIFIERS,
            "numbers": {k: list(map(list, v)) for k, v in NUMBER_WORDS.items()},
            "han_follow": _HAN_FOLLOW,
        },
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
).hexdigest()

_QUAL_RE = {
    cls: {lang: re.compile(pat) for lang, pat in by_lang.items()}
    for cls, by_lang in QUALIFIERS.items()
}
_NUM_RE = {lang: [(n, re.compile(pat)) for n, pat in pats] for lang, pats in NUMBER_WORDS.items()}
_ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
#: a Roman numeral is a run of I, V and X only (two letters or more): DC, CV, MV, LV, MM and XL are abbreviations
_ROMAN_RE = re.compile(r"^(?=[IVX]{2,}$)X{0,3}(IX|IV|V?I{0,3})$")
#: a capital letter standing alone (not glued to a letter or a digit of the Latin or Cyrillic alphabet)
_LONE_CAPITAL_RE = re.compile(r"(?<![0-9A-Za-zА-Яа-яЁё])[A-ZА-ЯЁ](?![0-9A-Za-zА-Яа-яЁё])")
#: after one of these a lone capital is a UNIT, not a designator: "Напряжение, В", "current (A)", "kW/A"
_UNIT_LEAD = ",([{/"
#: Cyrillic capitals that are the same designator as a Latin capital ("фаза А" is "phase A")
_CYR_TO_LAT = str.maketrans("АВСЕКМНОРТХ", "ABCEKMHOPTX")


# ------------------------------------------------------------------------------------------------ G3
def _han_value(run: str) -> int | None:
    """The integer a run of Han numeral characters writes, or None when it is not a well-formed number."""
    if all(c in _HAN_DIGIT for c in run):
        return int("".join(str(_HAN_DIGIT[c]) for c in run))  # positional: 二〇二五
    total, section, digit = 0, 0, None
    for c in run:
        if c in "〇零":
            if digit is not None:
                return None
            continue  # 三百零五: a placeholder between units
        if c in _HAN_DIGIT:
            if digit is not None:
                return None
            digit = _HAN_DIGIT[c]
        else:
            unit = _HAN_UNIT[c]
            if unit == 10000:
                total, section, digit = total + (section + (digit or 0)) * unit, 0, None
            else:
                section, digit = section + (1 if digit is None else digit) * unit, None
    return total + section + (digit or 0)


def han_numerals(folded: str) -> list[str]:
    """The numerals a Han name writes in Han characters. A run of two or more numeral characters is a number; a
    single one only after 第 or before a measure word (so the 一 of 一般 is not a numeral)."""
    out: list[str] = []
    for m in _HAN_RUN_RE.finditer(folded):
        run, before, after = m.group(0), folded[: m.start()][-1:], folded[m.end() :][:1]
        if len(run) == 1 and before != "第" and after not in _HAN_FOLLOW:
            continue
        if len(run) == 1 and run in _HAN_UNIT and run != "十":
            continue
        value = _han_value(run)
        if value is not None:
            out.append(str(value))
    return out


def _roman_value(token: str) -> int:
    total = 0
    for i, c in enumerate(token):
        v = _ROMAN[c]
        total += -v if i + 1 < len(token) and _ROMAN[token[i + 1]] > v else v
    return total


def is_unit_symbol(letter: str, dimension: str | None) -> bool:
    """Is this letter the unit symbol of that SI dimension, by the store's own unit table (Latin or Cyrillic: "V"
    and "В" are both volts)? Never raises; an unknown letter or no dimension is "no"."""
    if not dimension:
        return False
    try:
        got = si_recompute(1.0, letter)
    except Exception:  # noqa: BLE001 - a letter the unit table cannot read is simply not a unit
        return False
    return got is not None and got.dimension == dimension


def numerals(
    name: str, lang: str, *, value_type: str | None = None, dimension: str | None = None
) -> tuple[str, ...]:
    """Every numeral and designator a name carries, as a SORTED tuple of canonical strings (word order differs
    between languages, so order is not compared): digits of any script (folded), Han numerals, the closed number
    words of the language, Roman numerals (runs of I, V, X of two or more letters, as numbers), and single
    UPPERCASE letters (``L:A``; a Cyrillic capital that looks like a Latin one is the Latin one).

    WHEN A LONE CAPITAL IS A UNIT and is left out (review m2, narrowed by the controller's ruling D-930):
      * it follows a comma, an opening bracket or a slash: "Напряжение, В", "current (A)", "kW/A";
      * or it ends the name, the property is a QUANTITY, and the letter is the unit symbol of the dimension the
        property's own values carry ("电压 V" on a row whose values are in volts): ``value_type`` and
        ``dimension`` are that side's, and without them this case never applies.
    A bare capital after a word stays a DESIGNATOR: "phase A" against "phase B" is vetoed (INV.04: this guard is
    the only non-model check on the commonest designator form, and yield does not buy it back)."""
    cased = fold_cased(name)
    folded = cased.casefold()
    out = [t.lstrip("+") for t in numeric_token_sequence(cased)]
    if lang == "zh":
        out.extend(han_numerals(folded))
    for n, pat in _NUM_RE.get(lang, ()):
        out.extend(str(n) for _ in pat.finditer(folded))
    for tok in name_tokens(cased):
        if _ROMAN_RE.fullmatch(tok):
            out.append(str(_roman_value(tok)))
    for m in _LONE_CAPITAL_RE.finditer(cased):
        after_lead = m.start() > 0 and cased[: m.start()].rstrip()[-1:] in _UNIT_LEAD
        ends_name = not re.search(r"\w", cased[m.end() :])
        own_unit = ends_name and value_type == "quantity" and is_unit_symbol(m.group(0), dimension)
        if after_lead or own_unit:
            continue  # a unit symbol, not a designator
        lat = m.group(0).translate(_CYR_TO_LAT)
        if lat.isascii():
            out.append(f"L:{lat}")
    return tuple(sorted(out))


def g3_numerals(  # noqa: PLR0913 - one argument a fact of a side
    foreign: str,
    lang: str,
    key: str,
    *,
    row_type: str | None = None,
    row_dim: str | None = None,
    key_type: str | None = None,
    key_dim: str | None = None,
) -> bool | None:
    a = numerals(foreign, lang, value_type=row_type, dimension=row_dim)
    b = numerals(key, "en", value_type=key_type, dimension=key_dim)
    if not a and not b:
        return None
    return a != b


# ------------------------------------------------------------------------------------------------ G4
def qualifiers(name: str, lang: str) -> frozenset[str]:
    """The qualifier classes a name carries (closed list; blind to any qualifier not on it)."""
    folded = fold(name)
    return frozenset(
        cls for cls, by_lang in _QUAL_RE.items() if lang in by_lang and by_lang[lang].search(folded)
    )


def g4_qualifiers(foreign: str, lang: str, key: str) -> bool | None:
    a, b = qualifiers(foreign, lang), qualifiers(key, "en")
    if not a and not b:
        return None
    return a != b


# ------------------------------------------------------------------------------------------------ G1, G2, G6
def g1_value_type(row_type: str, key_type: str) -> bool:
    return row_type != key_type


def g2_dimension(row_dim: str | None, key_dim: str | None) -> bool | None:
    if row_dim is None or key_dim is None:
        return None
    return row_dim != key_dim


def g6_value_conflict(n_comparable: int, n_conflict: int) -> bool | None:
    """Veto when both sides have comparable values on a shared entity and MOST disagree beyond tolerance."""
    if n_comparable <= 0:
        return None
    return 2 * n_conflict > n_comparable


def dominant(values: Iterable[str | None]) -> str | None:
    """The most frequent non-null value; a tie goes to the smallest string (a fixed order, never dict order)."""
    counts = Counter(v for v in values if v)
    if not counts:
        return None
    top = max(counts.values())
    return min(v for v, n in counts.items() if n == top)


# ------------------------------------------------------------------------------------------------ report-only
_TOKEN_RE = re.compile(r"\S+")


def text_shape(value: str) -> str:
    """A coarse shape of a text value: number-like, one word, a short phrase or a long text."""
    folded = fold(value)
    if any(c.isdigit() for c in folded):
        return "number_like"
    n = len(_TOKEN_RE.findall(folded))
    if n <= 1:
        # an unspaced Han value has one "word" whatever its length
        return "word" if len(folded) <= 8 else "phrase"
    return "phrase" if n <= 4 else "long"


def signal_text_shape(row_values: Sequence[str], key_values: Sequence[str]) -> bool | None:
    a, b = dominant(map(text_shape, row_values)), dominant(map(text_shape, key_values))
    return None if a is None or b is None else a == b


def signal_entity_types(row_types: Iterable[str], key_types: Iterable[str]) -> float | None:
    a, b = set(row_types), set(key_types)
    return None if not a or not b else round(len(a & b) / len(a | b), 4)


def signal_wordlist(foreign: str, key: str, pairs: Mapping[str, frozenset[str]]) -> bool | None:
    """The ru-en word list (a discovery list of the store, never a merge rule): None when it does not know the
    foreign name, else whether it gives this key. ``pairs`` maps a folded foreign name to its folded English
    names (:func:`wordlist_index`)."""
    known = pairs.get(fold(foreign))
    return None if known is None else fold(key) in known


def wordlist_index(pairs: Iterable[tuple[str, str]]) -> dict[str, frozenset[str]]:
    out: dict[str, set[str]] = {}
    for foreign, english in pairs:
        out.setdefault(fold(foreign), set()).add(fold(english))
    return {k: frozenset(v) for k, v in out.items()}


def row_local(  # noqa: PLR0913 - one argument a fact
    *,
    foreign: str,
    lang: str,
    key: str,
    row_type: str,
    key_type: str,
    row_dim: str | None,
    key_dim: str | None,
    n_comparable: int,
    n_conflict: int,
) -> dict[str, bool | None]:
    """The five row-local guard facts of a pair, by guard id."""
    return {
        "G1": g1_value_type(row_type, key_type),
        "G2": g2_dimension(row_dim, key_dim),
        "G3": g3_numerals(
            foreign,
            lang,
            key,
            row_type=row_type,
            row_dim=row_dim,
            key_type=key_type,
            key_dim=key_dim,
        ),
        "G4": g4_qualifiers(foreign, lang, key),
        "G6": g6_value_conflict(n_comparable, n_conflict),
    }


ROW_LOCAL_GUARDS = ("G1", "G2", "G3", "G4", "G6")


# ------------------------------------------------------------------------------------------------ the C1 audit
_ASCII_DIGITS = "0123456789"
_WORD_RE = re.compile(r"[^\W\d_]{2,}")
C1_TRANSFORMS = (
    "case",
    "spacing",
    "zero_width",
    "persian_digits",
    "arabic_indic_digits",
    "full_width",
    "arabic_letters",
    "invisibles",
    "nbsp",
)


def c1_variants(name: str) -> dict[str, str]:
    """Spellings of one name that differ from it only in a way the card's C1 audit calls irrelevant. The guards
    must read every variant exactly as they read the name (:func:`c1_same`).

    ONE STATED LIMIT: case is changed only in words of two or more letters that are not Roman numerals. A single
    capital letter and a Roman numeral are designators BECAUSE of their case ("phase A", "class IV"), as in the
    store's own name check, so case is not irrelevant there and the audit does not claim it is.
    """

    def swap(m: re.Match[str]) -> str:
        tok = m.group(0)
        return tok if _ROMAN_RE.fullmatch(tok) else tok.swapcase()

    def zero_width(m: re.Match[str]) -> str:
        tok = m.group(0)
        return tok[:1] + "‌" + tok[1:2] + "‍" + tok[2:]

    def invisibles(m: re.Match[str]) -> str:
        tok = m.group(0)
        return tok[:1] + "\u200b" + tok[1:2] + "\u00ad" + tok[2:]

    wide = {ord(c): chr(ord(c) + 0xFEE0) for c in map(chr, range(0x21, 0x7F)) if c.isalnum()}
    return {
        "case": _WORD_RE.sub(swap, name),
        "spacing": "  "
        + re.sub(r"[ _]", lambda m: "_ " if m.group(0) == " " else "  ", name)
        + " ",
        "zero_width": _WORD_RE.sub(zero_width, name),
        "persian_digits": name.translate(str.maketrans(_ASCII_DIGITS, fa_fold.PERSIAN_DIGITS)),
        "arabic_indic_digits": name.translate(
            str.maketrans(_ASCII_DIGITS, fa_fold.ARABIC_INDIC_DIGITS)
        ),
        "full_width": name.translate(wide),
        "arabic_letters": name.translate(str.maketrans("یک", "يك")),
        # a byte-order mark, a left-to-right and a right-to-left mark around the name; a zero-width space and a
        # soft hyphen inside every word
        "invisibles": "\ufeff\u200e" + _WORD_RE.sub(invisibles, name) + "\u200f",
        "nbsp": name.replace(" ", "\u00a0"),
    }


def c1_same(name: str, variant: str, lang: str) -> bool:
    """Do the guards read the variant as they read the name? The fold, the numerals and the qualifier classes."""
    return (
        fold(name) == fold(variant)
        and numerals(name, lang) == numerals(variant, lang)
        and qualifiers(name, lang) == qualifiers(variant, lang)
    )


def c1_audit(names: Iterable[str], lang: str) -> dict[str, dict[str, int]]:
    """transform -> how many names it changed, and for how many of those the guards read the variant differently."""
    out = {t: {"changed": 0, "differing": 0} for t in C1_TRANSFORMS}
    for name in names:
        for t, variant in c1_variants(name).items():
            if variant != name:
                out[t]["changed"] += 1
                out[t]["differing"] += not c1_same(name, variant, lang)
    return out
