"""OI-1303 follow-up (D-3729): a fact under an EMPTY property word is not minted when a NAMED twin carries it.

The extraction often files one printed value twice: 'Northam | value | 4.1 mm' beside 'Northam | rainfall | 4.1 mm'. The
first says nothing the second does not. It is dropped ONLY when such a twin stands in the same chunk's payload, so no
value can be lost: a value no named fact carries is kept, whatever its property is called.

THE EMPTY WORD: the whole attribute is one bare word for 'value', 'datum' or 'indicator' (:data:`EMPTY`; en, ru, es, zh,
fa, ar, de, fr, it, pt). The word is matched, never the claim's language. With a number or another word beside it, it
says something and is kept.

THE TWIN (:func:`carries`) is another staged claim of the SAME CHUNK that says all the fact says, with a name:

* its property holds a word that names something (:func:`names_something`), so a twin is never itself dropped by this
  rule: the outcome does not depend on the order of the claims, and a second application drops nothing;
* the same subject, spelled the same (so the same row and the same class-example verdict), and the same language;
* the same PRINTED value: the same value anchor and cited span, the same text after normalising, the same normalised
  magnitude, sign and bounds, the same unit (or the fact states none), the same polarity, modality and hedge;
* every condition of the fact's scope (:func:`_scope_carried`): under the same key the same value, signs, comparison
  marks and decimal points included; a condition whose key the twin has not, by an equal value under a key of its own or
  by the same words in its property, each serving one condition, and never by a bare figure, letter or true / false;
* the same or better STANDING. Everything the mint reads to make a fact advisory is compared or follows from what is
  equal (language, cited span, quote): the support verdict, the recovered and judge-rescued marks, the staged advisory
  facts, the overlap admission. With the one-sighting demotion on, the twin must hold every pass of the fact.

The caller hands in the claims every OTHER rule leaves out (:mod:`km.claims.staged_filters`): they are no twins. The
decision reads one chunk's payload alone, so a partial re-extract decides as a whole document does.

What a PERSON does to the twin (supersede it, suppress its property), before or after, is done to the fact itself, and
is not undone by minting its nameless copy: a twin that waits for a person because a superseded reading stands at the
same place (``supersession_pending``), or whose property a person darkened, is still the twin. THE LEVER ``[claims].catch_all_twin_drop``: km.toml-only, strict bool, default FALSE;
fresh mints only; reversal = lever off + re-resolve. It drops no relation.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from km.claims import compare, si_units, value_canon, write_norm
from km.claims.entity_lint import clean_mint_surface
from km.claims.judge_rescue import is_rescue
from km.claims.support import BOUNDARY_KEY
from km.common.config import ConfigError, cfg_value

CONFIG_KEY = "claims.catch_all_twin_drop"
DROP_DEFAULT: bool = False
VERSION = "catch-all-twin-v1"
#: Pairs of ids kept in the census block (counts are exact beyond it).
MAX_PAIRS = 100

_TOKEN_RE = re.compile(r"[^\W_]+")


def enabled(cfg: dict | None) -> bool:
    """Is ``[claims].catch_all_twin_drop`` on? ABSENT => False. STRICT: a non-boolean raises."""
    value = cfg_value(cfg or {}, CONFIG_KEY, DROP_DEFAULT)
    if not isinstance(value, bool):
        raise ConfigError(
            f"{CONFIG_KEY} must be a TOML boolean, got {value!r} ({type(value).__name__}): a quoted 'false' is "
            "truthy and would silently switch the twin drop ON"
        )
    return value


@lru_cache(maxsize=8192)
def fold(s: str) -> str:
    """One spelling a word: NFKC, casefolded, zero-width marks and Arabic vowel signs removed, digits of every script as
    ASCII, Arabic yeh / kaf as Persian."""
    out = []
    for ch in unicodedata.normalize("NFKC", s):
        cat = unicodedata.category(ch)
        if cat == "Cf" or "\u064b" <= ch <= "\u0652":
            continue
        out.append(str(unicodedata.decimal(ch)) if cat == "Nd" else ch)
    return "".join(out).replace("\u064a", "\u06cc").replace("\u0643", "\u06a9").casefold()


#: The empty property words. A word that means something definite in another listed language is LEFT OUT ('data': a date
#: in Italian and Portuguese; 'Datum': a date in German), as is every word that says something of a thing (range,
#: amount, number, level, share, result).
EMPTY = frozenset(
    fold(w)
    for w in (
        *("value", "values", "значение", "значения", "valor", "valores", "值", "数值", "數值"),
        *("مقدار", "مقادیر", "قيمة", "القيمة", "قيم", "القيم", "wert", "werte", "zahlenwert", "zahlenwerte"),
        *("valeur", "valeurs", "valore", "valori"),
        *("данные", "dato", "datos", "数据", "數據", "داده", "داده‌ها", "بيانات", "البيانات"),
        *("angabe", "angaben", "donnée", "données", "dati", "dado", "dados"),
        *("indicator", "indicators", "показатель", "показатели", "indicador", "indicadores", "指标", "指標"),
        *("شاخص", "مؤشر", "المؤشر", "indikator", "indikatoren", "indicateur", "indicateurs"),
        *("indicatore", "indicatori"),
    )
)  # fmt: skip
#: Words too thin to make a property a NAME: a twin needs one word beyond these and :data:`EMPTY`. They only keep.
THIN = frozenset(
    fold(w)
    for w in (
        *("data", "datum", "number", "amount", "quantity", "figure", "level", "range", "result", "item", "entry"),
        *("field", "column", "row", "cell", "parameter", "text", "content", "fact", "unit", "type", "name"),
        *("число", "номер", "количество", "уровень", "диапазон", "результат", "столбец", "графа", "строка"),
        *("параметр", "текст", "содержание", "тип", "número", "cantidad", "nivel", "rango", "resultado"),
        *("columna", "fila", "parámetro", "texto", "contenido", "tipo", "nombre", "数字", "数量", "水平", "范围"),
        *("结果", "列", "行", "参数", "内容", "عدد", "تعداد", "سطح", "محدوده", "نتیجه", "ستون", "ردیف", "متن"),
        *("رقم", "كمية", "مستوى", "نطاق", "نتيجة", "عمود", "صف", "نص", "نوع", "zahl", "nummer", "menge", "stufe"),
        *("bereich", "ergebnis", "spalte", "zeile", "inhalt", "typ", "nombre", "quantité", "niveau", "plage"),
        *("résultat", "colonne", "ligne", "paramètre", "texte", "contenu", "numero", "quantità", "livello"),
        *("intervallo", "risultato", "colonna", "riga", "parametro", "testo", "quantidade", "nível", "faixa"),
        *("coluna", "linha", "conteúdo"),
        # the empty words' other cases, and an example's or a part's number
        *("значений", "значению", "значением", "значениях", "показателя", "показателей", "wertes", "werten"),
        *("example", "part", "пример", "часть", "ejemplo", "parte", "示例", "例", "مثال", "بخش", "جزء"),
        *("beispiel", "teil", "exemple", "partie", "esempio", "exemplo"),
        # words that only join: 'value of the ...'
        *("the", "an", "of", "at", "in", "on", "to", "by", "for", "from", "with", "per", "as", "and", "or", "is"),
        *("в", "во", "на", "для", "при", "по", "из", "от", "до", "за", "со", "об", "ко", "или", "это", "не"),
        *("de", "del", "el", "la", "los", "las", "en", "por", "para", "con", "al", "un", "una", "su", "se"),
        *("da", "do", "das", "dos", "em", "no", "na", "nos", "nas", "com", "um", "uma", "ao"),
        *("le", "les", "des", "du", "et", "ou", "pour", "dans", "sur", "au", "aux", "une", "par"),
        *("il", "lo", "gli", "di", "della", "dei", "degli", "delle", "dello", "nel", "nella", "ed"),
        *("der", "die", "den", "dem", "von", "für", "im", "am", "und", "oder", "ein", "eine", "bei", "zu"),
        *("به", "در", "از", "برای", "با", "که", "این", "آن", "یا", "في", "من", "على", "إلى", "عن", "أو", "的", "和"),
    )
)  # fmt: skip


def is_empty(attribute: str | None) -> bool:
    """Is the whole attribute one empty word?"""
    toks = _TOKEN_RE.findall(fold(attribute or ""))
    return len(toks) == 1 and toks[0] in EMPTY


def _unspaced(w: str) -> bool:
    return any("\u3400" <= c <= "\u9fff" or "\u3040" <= c <= "\u30ff" for c in w)


def names_something(attribute: str | None) -> bool:
    """Does the attribute hold a word (two letters, or one of a script written without spaces) that is neither empty nor
    thin?"""
    return any(
        w not in EMPTY and w not in THIN and (len(w) > 1 or _unspaced(w))
        for t in _TOKEN_RE.findall(fold(attribute or ""))
        if (w := t.strip("0123456789")) and any(c.isalpha() for c in w)
    )


# --------------------------------------------------------------------------- what the two claims say

_MINUS = str.maketrans({"\u2212": "-", "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-"})


def _plain(value: Any) -> str:
    """NFKC, ASCII digits, one minus sign, single spaces; case and every other mark stay."""
    s = "".join(
        str(unicodedata.decimal(c)) if unicodedata.category(c) == "Nd" else c
        for c in unicodedata.normalize("NFKC", str(value if value is not None else ""))
        if unicodedata.category(c) != "Cf"
    ).translate(_MINUS)
    return " ".join(s.split())


def _close(s: str) -> str:
    return re.sub(r"(?<=\d) (?=[^\d\s])|(?<=[^\d\s]) (?=\d)", "", s)


def printed(value: Any) -> str:
    """The value's text after normalising: :func:`_plain`, with no space between a digit and a sign or a letter
    ('5 %' = '5%'). Case and every digit, separator and sign stay: 'mW' is not 'MW', '5 10' not '510'."""
    return _close(_plain(value))


def _norm(c: Mapping[str, Any]) -> Any:
    v = c.get("value_norm")
    d = write_norm.normalize_claim_value_norm(
        c.get("value_type"), c.get("value_raw"), v, intervals=True, si=True
    )
    return d.value_norm if d.value_norm is not None else v


#: What a quantity's unit field holds when it states no unit.
_NO_UNIT = frozenset({"", "none", "null", "unknown", "dimensionless", "unitless", "-", "1"})


def _unit(norm: Mapping[str, Any]) -> str:
    u = " ".join(str(norm.get("unit") or "").replace("_", " ").split())
    return "" if u.casefold() in _NO_UNIT else u


def _same_norm(fact: Any, twin: Any) -> bool:
    if fact is None:
        return True
    if not (isinstance(fact, Mapping) and isinstance(twin, Mapping)):
        return type(fact) is type(twin) and fact == twin
    # the SI figure is derived from magnitude and unit: those two are what is compared
    a = {k: v for k, v in fact.items() if k != "unit" and not str(k).startswith("si")}
    b = {k: v for k, v in twin.items() if k != "unit" and not str(k).startswith("si")}
    return a == b and _unit(fact) in ("", _unit(twin))


def _scope(c: Mapping[str, Any]) -> dict:
    s = c.get("scope")
    s = {k: v for k, v in s.items() if v not in (None, "")} if isinstance(s, Mapping) else {}
    return compare.normalize_scope_keys(s)[0]


_COMPARE = str.maketrans(
    {"\u2265": ">=", "\u2264": "<=", "\u2a7e": ">=", "\u2a7d": "<=", "\u2267": ">=", "\u2266": "<="}
)
_YEAR = re.compile(r"(?:1[5-9]|20)\d\d")
_LETTERS = re.compile(r"[^\W\d_]+")


def _condition(value: Any) -> str:
    """A condition's value, normalised: '\u2265' is '>='; a number and its text are one. Case is read only where it may mean
    something (a figure with its unit, a symbol)."""
    if not isinstance(value, str):
        canon = value_canon.canon_scope_value(value)
        value = json.dumps(canon, sort_keys=True, ensure_ascii=False)
    s = _plain(value).translate(_COMPARE)
    return s if _cased(s) else s.casefold()


def _cased(s: str) -> bool:
    return len(s) < 4 or any(c.isdigit() for c in s)


def _said(value: Any) -> str:
    """A condition's value as it is compared: every sign, comparison mark, decimal point and unit stays ('-20 °C' is not
    '20 °C', '1.5' not '1-5')."""
    return _close(_condition(value))


def _short(said: str) -> bool:
    """A value too short to say what it is a value OF: a figure (with its marks and its unit; not a four-digit year), a
    single letter, true or false. It is the same condition only under the same key."""
    if said in ("true", "false") or not said:
        return True
    if _YEAR.fullmatch(said):
        return False
    words = _LETTERS.findall(said)
    if all(len(w) == 1 for w in words):
        return True
    return any(c.isdigit() for c in said) and all(_is_unit(w) for w in words)


def _is_unit(word: str) -> bool:
    try:
        return si_units._parse_unit(word) is not None
    except Exception:  # noqa: BLE001 — a parser refusal is "not a unit"
        return False


def _scope_carried(fact: Mapping[str, Any], twin: Mapping[str, Any]) -> bool:
    """Is every condition of the fact on the twin? Under the same key the values must be equal. A condition whose key the
    twin has not is met by an equal value under a key the fact has not, else by the same words in the twin's property,
    and never when it is :func:`_short`. Each value and each stretch of the property serves ONE condition."""
    a, b = _scope(fact), _scope(twin)
    if any(_said(b[k]) != _said(v) for k, v in a.items() if k in b):
        return False
    free = [_said(v) for k, v in b.items() if k not in a]
    words = _plain(twin.get("attribute_surface")).translate(_COMPARE)
    rest = [_condition(v) for k, v in a.items() if k not in b]
    # the longest first, so that what is met does not depend on the order of the keys
    for text in sorted(rest, key=lambda s: (-len(s), s)):
        said = _close(text)
        if _short(said):
            return False
        if said in free:
            free.remove(said)
            continue
        m = re.search(
            rf"(?<![\w.,+<>=~±!/-]){re.escape(text)}(?![\w%°])(?![.,/-]\d)",
            words,
            0 if _cased(text) else re.IGNORECASE,
        )
        if m is None:
            return False
        words = f"{words[: m.start()]}|{words[m.end() :]}"
    return True


_VERDICT = {"SUPPORTED": 2, "PARTIAL": 1}


def _passes(c: Mapping[str, Any]) -> set:
    return set(c.get("sighting_passes") or ())


def _stands(fact: Mapping[str, Any], twin: Mapping[str, Any], *, demotes: bool) -> bool:
    """Would the twin be minted with the fact's standing or a better one? A mark may stand on the twin only where it
    stands on the fact."""
    sf, st = fact.get("support"), twin.get("support")
    vf = _VERDICT.get(str(sf.get("verdict")), 0) if isinstance(sf, Mapping) else 0
    vt = _VERDICT.get(str(st.get("verdict")), 0) if isinstance(st, Mapping) else 0
    marks = (
        lambda c: bool((c.get("support") or {}).get(BOUNDARY_KEY)),
        lambda c: is_rescue(c.get("support")),  # an undo act may take a rescue back
        lambda c: bool(c.get("overlap_admit")),
        lambda c: bool(c.get("born_advisory")),
        lambda c: bool(c.get("figure_text")),
    )
    return (
        vt >= vf
        and all(m(fact) or not m(twin) for m in marks)
        and (not demotes or _passes(fact) <= _passes(twin))
    )


_EQUAL = (
    "entity_surface",
    "char_start",
    "char_end",
    "quote",
    "language",
    "polarity",
    "modality",
    "source_confidence",
)


def _place(c: Mapping[str, Any]) -> tuple:
    """Subject (as resolve keys it) and the printed place of the value: what a fact and its twin share before anything
    is compared."""
    sup = c.get("support")
    va = sup.get("value_anchor") if isinstance(sup, Mapping) else None
    at = tuple(va) if isinstance(va, list | tuple) else (c["char_start"], c["char_end"])
    return clean_mint_surface(str(c["entity_surface"])).casefold(), at


def carries(fact: Mapping[str, Any], twin: Mapping[str, Any], *, demotes: bool = False) -> bool:
    """Does ``twin`` say everything ``fact`` says, under a property that names something, with its standing or a better
    one? Both are staged claims of one chunk."""
    return (
        names_something(twin.get("attribute_surface"))
        and _place(fact) == _place(twin)
        and all(fact.get(k) == twin.get(k) for k in _EQUAL)
        and fact.get("value_type") in ("text", twin.get("value_type"))
        and printed(fact.get("value_raw")) == printed(twin.get("value_raw"))
        and _same_norm(_norm(fact), _norm(twin))
        and _scope_carried(fact, twin)
        and _stands(fact, twin, demotes=demotes)
    )


def carried(
    claims: Sequence[Mapping[str, Any]], *, gone: Set[int] = frozenset(), demotes: bool = False
) -> dict[int, int]:
    """``position of a fact -> position of its twin`` over ONE chunk's claims. ``gone``: positions another rule leaves
    out, which are neither facts to drop nor twins. Pure."""
    empty = [
        i for i, c in enumerate(claims) if i not in gone and is_empty(c.get("attribute_surface"))
    ]
    if not empty:
        return {}
    named: dict[tuple, list[int]] = defaultdict(list)
    for i, c in enumerate(claims):
        if i not in gone and names_something(c.get("attribute_surface")):
            named[_place(c)].append(i)
    out: dict[int, int] = {}
    for i in empty:
        twins = [
            t
            for t in named.get(_place(claims[i]), ())
            if carries(claims[i], claims[t], demotes=demotes)
        ]
        if twins:
            # the smallest id: the pair the census names does not depend on the payload's order either
            out[i] = min(twins, key=lambda t: (str(claims[t].get("claim_id")), t))
    return out


# --------------------------------------------------------------------------- the document


@dataclass
class TwinReport:
    """The ``catch_all_twin`` block of the label-less census row: counts and ids only."""

    on: bool = False
    would_drop: int = 0
    dropped: int = 0
    by_language: dict[str, int] = field(default_factory=dict)
    #: [the fact's claim id, its twin's]
    pairs: list[list[str]] = field(default_factory=list)
    #: a defect in the rule: its class, and the chunks it kept whole
    error: str | None = None
    chunks_failed: int = 0

    def block(self) -> dict:
        return {
            "version": VERSION,
            "drop": self.on,
            "would_drop": self.would_drop,
            "dropped": self.dropped,
            "by_language": dict(sorted(self.by_language.items())),
            "claim_ids": [list(p) for p in self.pairs],
            "error": self.error,
            "chunks_failed": self.chunks_failed,
        }


def plan(
    staged: Iterable[tuple[Any, Mapping[str, Any]]],
    gone: Set[tuple[str, int]],
    *,
    on: bool,
    demotes: bool,
) -> tuple[set[tuple[str, int]], TwinReport]:
    """The positions the rule would drop, over what the other rules leave, and their census. A defect keeps its chunk's
    claims and is counted; it never stops the stage."""
    report = TwinReport(on=on)
    out: set[tuple[str, int]] = set()
    for chunk_id, payload in staged:
        cid = str(chunk_id)
        claims = payload.get("claims") or []
        try:
            found = carried(
                claims, gone={i for i in range(len(claims)) if (cid, i) in gone} if gone else frozenset(),
                demotes=demotes,
            )  # fmt: skip
        except Exception as exc:  # noqa: BLE001 — a defect in a drop rule keeps the facts
            report.error, report.chunks_failed = type(exc).__name__, report.chunks_failed + 1
            continue
        for i, t in found.items():
            out.add((cid, i))
            lang = str(claims[i].get("language") or "und")
            report.by_language[lang] = report.by_language.get(lang, 0) + 1
            if len(report.pairs) < MAX_PAIRS:
                report.pairs.append(
                    [str(claims[i].get("claim_id")), str(claims[t].get("claim_id"))]
                )
    report.would_drop = len(out)
    report.dropped = len(out) if on else 0
    return out, report
