"""A NUMBERED LABEL INSIDE A DOCUMENT IS NO THING OF ITS OWN (OI-1370; INV.04): "Article 128", "Figure 3", "Annex B" of two
documents are two things, so code never joins such names ACROSS documents. :func:`is_part_label` says it of a name; asked
by the key join (km.graph.subjects.identity) and by the listed-only attach (km.graph.subjects.listed). Inside one document
nothing changes, and the link stage still asks the model about such a pair: two files of one text, or a text and its
translation, do share their labels, which no shape can say.

THE RULE: a name made of NOTHING BUT words for a part of a text and their numbers. The signal that separates a label from a
name, in every language, is what else the name holds: "Article 5 GDPR", "Section 8 housing", "Figure 8 Island" and "Chapter
11 (bankruptcy)" carry a word of their own; "Route 66", "Boeing 737" and "ISO 9001" have no part word. It is asked of the
name key, which is in the WRITTEN script (an entity's canonical name is romanised for Cyrillic). The words of all languages are read
together: a passage's language label is often another's or 'und', and no word here is a common name's in another of them.

LEFT OUT ON PURPOSE (such names stay joinable): formula (Formula 1), line, phase, level, group, class, model, version;
English 'title' (Title IX, Title 42 name one law or code each); Persian 'اصل' (an article of the constitution, not of any
text); Russian 'схема 1д', 'схема 3с' (the customs union's named ways to declare or certify conformity); a part with three
digits (21 CFR Part 211), a section with a codified number (§ 1910.134), a number of four digits or
more on a word that is no article, section, clause, paragraph or page (a circular's own number); initials after the number
(art. 5 c.p.: a code of law).

WHAT CODE CANNOT TELL: "Section 230", "Chapter 11", "Part 15" or "Article 50" standing alone for one known law, "Article
VIII" of one convention in two reports about it. They are written like any label, so they stay apart until the model or a
person joins them (split over merge).

NOT ADMISSION'S LISTS (km.graph.subjects.admit): those make a row a holder, which takes it out of the graph; this only
withholds a join by code, so it can read more words. Pure: no I/O, no lever."""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Final

from km.common.lang import Script, script_of
from km.graph.contract.name_key import name_key

__all__ = ["is_part_label"]

#: Arabic-script letters with two code points or a carrier mark; tatweel and the vowel marks are dropped
_ARABIC: Final[dict[int, str | None]] = {
    **{ord(a): b for a, b in zip("ىيكأإآٱةۀ", "ییکااااهه", strict=True)},
    0x640: None,
    **{c: None for c in range(0x64B, 0x656)},  # 0x654: a hamza written as a mark of its own
}


def _plain(c: str) -> str:
    """A digit of any script as 0-9; a Latin letter without its accents ("capitulo" is written for "capítulo")."""
    if unicodedata.category(c) == "Nd":
        return str(unicodedata.digit(c))
    if script_of(c) is Script.LATIN:
        return "".join(x for x in unicodedata.normalize("NFKD", c) if not unicodedata.combining(x))
    return c


def _fold(s: str) -> str:
    return "".join(map(_plain, name_key(s).translate(_ARABIC)))


def _set(*lines: str) -> frozenset[str]:
    return frozenset(_fold(w) for line in lines for w in line.split())


#: words for a part whose numbers run high in a law or a book: no limit on the number
_LONG: Final = _set(
    "article articles section sections clause clauses paragraph paragraphs page pages",
    "статья статьи статье статью статьей статьёй статей статьям статьях пункт пункта пункте пункту пунктом пункты пунктов",
    "страница страницы странице страницу",
    "artículo artículos párrafo párrafos página páginas artigo artigos parágrafo parágrafos",
    "paragraphe paragraphes articolo articoli comma commi paragrafo paragrafi pagina pagine",
    "artikel artikels paragraphen seite seiten",
    "ماده مواد صفحه المادة مادة والمادة للمادة المواد الفصل فصل الصفحة صفحة",
)
#: a part: with three digits it is a codified part's own number
_PART: Final = _set(
    "part parts subpart часть части частью parte partes parti partie parties teil teile"
)
_HEADS: Final = (
    _LONG
    | _PART
    | _set(
        # en
        "subsection subsections chapter chapters figure figures table tables annex annexes appendix appendices item items",
        "step steps equation equations note notes footnote footnotes subparagraph subclause schedule exhibit attachment box",
        "chart diagram listing example fig figs",
        # ru
        "раздел раздела разделе разделу разделом разделы разделов подраздел подраздела подразделе глава главы главе главу",
        "главой рисунок рисунка рисунке рисунком рисунки рисунков таблица таблицы таблице таблицу таблицей таблиц",
        "приложение приложения приложении приложению приложением подпункт подпункта подпункте подпункты шаг шага шаге",
        "уравнение уравнения уравнении примечание примечания примечании сноска сноски параграф параграфа параграфе абзац",
        "рис табл абзаца абзаце схема схемы диаграмма пример",
        # es
        "sección secciones apartado apartados capítulo capítulos título figura figuras tabla tablas cuadro cuadros anexo",
        "anexos apéndice apéndices ítem ítems paso pasos ecuación ecuaciones nota notas cláusula cláusulas inciso numeral",
        "literal gráfico gráfica recuadro diagrama ejemplo punto",
        # pt
        "secção secções seção seções tabela tabelas quadro quadros apêndice apêndices itens passo passos equação equações",
        "alínea alíneas exemplo",
        # fr
        "chapitre chapitres titre tableau tableaux annexe annexes appendice étape étapes équation équations alinéa alinéas",
        "encadré graphique schéma exemple",
        # it
        "sezione sezioni capitolo capitoli capo titolo tabella tabelle allegato allegati equazione equazioni clausola",
        "riquadro grafico schema esempio",
        # de
        "abschnitt abschnitts unterabschnitt kapitel kapitels titel abbildung abbildungen bild tabelle tabellen anhang",
        "anhangs anlage anlagen schritt gleichung gleichungen anmerkung fußnote absatz absatzes satz ziffer punkt diagramm",
        "beispiel",
        # fa
        "بخش باب بند جدول شکل نمودار پیوست ضمیمه مرحله گام معادله رابطه یادداشت تبصره پاورقی پاراگراف قسمت مبحث گفتار مثال",
        # ar
        "القسم قسم الباب البند الفقرة فقرة الجدول الشكل الملحق ملحق المرفق مرفق الخطوة خطوة المعادلة الملاحظة ملاحظة",
        "الحاشية الجزء جزء المبحث المطلب الرسم المثال",
    )
)
#: abbreviations (the unmistakable ones, "fig 2", are heads above): read only with their full stop and a number right after it ("art. 5"; never "Tab S9", "P.O. 1.1")
_SHORT_LONG: Final = _set("art arts sec sect cl para paras p pp ст п пп стр с pág pag párr abs")
_SHORT: Final = _SHORT_LONG | _set(
    "fig figs tab ch chap app eq eqs гл разд рис табл прил абз прим cap capp abb kap ziff anh"
)
#: between a part word and its number, or between two numbers
_JOINERS: Final = _set(
    "no nº n° n nr num number número numero numéro nummer номер شماره رقم",
    "& and und et y e и و to تا",
)
#: ordinals, and the numbers written as words; a cardinal is read after a part word only ("Part Two", not "two steps")
_ORDINALS: Final = _set(
    "first second third fourth fifth sixth seventh eighth ninth tenth",
    "первый первая первое второй вторая второе третий третья третье четвертый четвёртый четвертая четвёртая пятый пятая",
    "шестой шестая седьмой седьмая восьмой восьмая девятый девятая десятый десятая",
    "primero primera primer segundo segunda tercero tercera cuarto cuarta quinto quinta sexto sexta séptimo séptima octavo",
    "octava noveno novena décimo décima único única",
    "primeiro primeira terceiro terceira quarto quarta sétimo sétima oitavo oitava nono nona",
    "premier première deuxième seconde troisième quatrième cinquième sixième septième huitième neuvième dixième",
    "primo prima secondo seconda terzo terza sesto sesta settimo settima ottavo ottava decimo decima unico",
    "erster erste erstes zweiter zweite zweites dritter dritte drittes vierter vierte viertes fünfter fünfte fünftes",
    "sechster sechste siebter siebte achter achte neunter neunte zehnter zehnte",
)
_CARDINALS: Final = _set(
    "one two three four five six seven eight nine ten eleven twelve bis ter unique",
    "اول دوم سوم چهارم پنجم ششم هفتم هشتم نهم دهم یازدهم دوازدهم سیزدهم چهاردهم پانزدهم شانزدهم هفدهم هجدهم نوزدهم",
    "بیستم چهلم پنجاهم شصتم هفتادم هشتادم نودم صدم یکم نخست یک دو سه چهار پنج شش هفت هشت نه ده بیست سی چهل پنجاه شصت",
    "هفتاد هشتاد نود صد یکصد دویست سیصد الف مکرر",
    "الأول الأولى الثاني الثانية الثالث الثالثة الرابع الرابعة الخامس الخامسة السادس السادسة السابع السابعة الثامن",
    "الثامنة التاسع التاسعة العاشر العاشرة الحادي الحادية عشر عشرة العشرون العشرين الثلاثون الثلاثين الأربعون الأربعين",
    "الخمسون الخمسين الستون الستين السبعون السبعين الثمانون الثمانين التسعون التسعين المائة المئة مكرر جديدة",
)
#: a Roman numeral below 90 ("cc", "ci", "cv" and "mix" are none)
_ROMAN: Final = r"(?=[ivxl])(?:xl|l?x{0,3})(?:ix|iv|v?i{0,3})"
_LETTER: Final = r"[^\W\d_]"
#: a number with a letter or two before it or an ending after it (s12, 2b, 5th, 5.º, 5-го), a Roman numeral, one letter
_DIGITS: Final = re.compile(rf"{_LETTER}{{0,2}}\d+(?:{_LETTER}|st|nd|rd|th|er|re|ème|го|ый|ая)?")
_NUMBER: Final = re.compile(rf"{_DIGITS.pattern}|{_ROMAN}|{_LETTER}")
_FRONT: Final = re.compile(r"\d+(?:st|nd|rd|th|er|re|ème|a|o|й|я|е|го|ый|ая)")
_AFTER_SHORT: Final = re.compile(rf"{_LETTER}?\d.*|{_ROMAN}")
_TOKEN: Final = re.compile(r"§+|[^\W_]+[º°ª]?\.?|&")
#: a number written against its word ("figura15")
_GLUED: Final = re.compile(r"(?<=[^\W\d_]{3})(?=\d)")
#: what may stand between the tokens; any other sign makes it a name ("Table<T>")
_BETWEEN: Final = frozenset(" ,.-/():;#*'[]،؛_º°ª")
#: a codified section's number: a dotted number with three digits on one side of the dot
_CODIFIED: Final = re.compile(r"\d{3}\.\d|\d\.\d{3}")
#: a named conformity scheme: 'схема' and a number with the letter д or с, a Latin letter typed for it included
_SCHEME: Final = re.compile(r"\bсхем[аы]\b.*\d\s?[дсdc]\b")
_CODIFIED_HEAD: Final = re.compile(r"§|sections?\b|sec\.")

_HAN_NUMBER: Final = r"(?:\d+|[〇零一二三四五六七八九十百千]+)"
_HAN_UNIT: Final = r"(?:条|條|章|小?节|小?節|款|项|項|目|页|頁|步|部分|编|編|篇|段)"
_HAN_HEAD: Final = r"(?:附录|附錄|附件|附表|附图|附圖|图表|圖表|表格|表|图|圖|步骤|步驟|公式|式|注释|注|例|章节|章節|条款|條款)"
_HAN_LETTER: Final = r"[a-z](?![a-z])"
_HAN_SUB: Final = r"(?:\s*[(][a-z][)])?"  # 图2(a), 第三条(b)
#: Chinese, written with or without spaces: a run of 第三条, 第2款, 图3-1, 附录A
_HAN: Final = re.compile(
    rf"(?:第\s*[(]?{_HAN_NUMBER}[)]?\s*{_HAN_UNIT}(?:之{_HAN_NUMBER})?{_HAN_SUB}\s*"
    rf"|{_HAN_HEAD}\s*[(]?(?:{_HAN_LETTER})?(?:{_HAN_NUMBER})?(?:(?<=[\da-z])[a-z])?"
    rf"(?:[.\-/~、]{_HAN_NUMBER}[a-z]?)*[)]?(?<=[\da-z)〇零一二三四五六七八九十百千]){_HAN_SUB}\s*)+"
)


def _tokens(s: str) -> bool:
    """The rule for a name written with spaces."""
    if any(c not in _BETWEEN for c in _TOKEN.sub("", s)):
        return False
    toks = _TOKEN.findall(_GLUED.sub(" ", s))
    words = [t.rstrip(".").rstrip("º°ª") or t.rstrip(".") for t in toks]
    heads = numbers = 0
    initial = False  # the token before was one letter with a full stop: "c.p." after a number is a code's initials
    for i, (tok, w) in enumerate(zip(toks, words, strict=True)):
        one = len(w) == 1 and w.isalpha()
        was, initial = initial, one and tok.endswith(".")
        last = i + 1 == len(words)
        if w in _HEADS or w.startswith("§"):
            heads += 1
        elif (
            w in _SHORT and tok.endswith(".") and not last and _AFTER_SHORT.fullmatch(words[i + 1])
        ):
            heads, initial = heads + 1, False
        elif w in _JOINERS and heads and not last:
            initial = False
        elif w in _ORDINALS or (
            heads and (w in _CARDINALS or (w[0] == "و" and w[1:] in _CARDINALS))
        ):
            numbers += 1
        elif _NUMBER.fullmatch(w) if heads else (_FRONT.fullmatch(w) or (w.isdigit() and tok != w)):
            if was and one:
                return False
            numbers += 1
        else:
            return False
    if not heads or not numbers:
        return False
    longest = max((len(d) for d in re.findall(r"\d+", s)), default=0)
    said = set(words)
    if longest >= 3 and said & _PART:
        return False
    if longest >= 4 and not (said & (_LONG | _SHORT_LONG) or "§" in s):
        return False
    if _SCHEME.search(s):
        return False
    return not (_CODIFIED_HEAD.match(s) and _CODIFIED.search(s))


@lru_cache(maxsize=65536)
def is_part_label(name: str) -> bool:
    """``name`` (a surface or a name key) is nothing but the label of a part of a text (the module text)."""
    s = _fold(name)
    if not s or len(s) > 80:
        return False
    if any(script_of(c) is Script.HAN for c in s):
        return _HAN.fullmatch(s) is not None
    return _tokens(s)
