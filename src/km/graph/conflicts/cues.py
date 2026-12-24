"""THE WORD LISTS of machine supersession (DESIGN-KG 1.8.3 S-b, S-c; R-147-43; P-1 signed, R-147-82). CLOSED, per
language, and only English and Russian have them: any other language has no S-b and no S-c (fail closed: the pair is
disclosed or held, never superseded). A language joins when its cell comes near a ':supersede' gate, with its own fixtures.

A REPLACEMENT CUE HAS A DIRECTION. "A replaces B" and "A is replaced by B" hold the same words and say opposite things,
so each cue says on which side of it the NEW statement stands. A form whose direction the words alone do not settle is in
no list: "replaced" without its "by"; "instead of", an alternative; Russian "заменил" and "заменяют", where a value that
does not decline is subject and object alike.

THE SENTENCE IS READ BY SHAPE, NOT SEARCHED (``evidence``). Between a value and its cue only :data:`GLUE` may stand, after
the last value only :data:`TAIL`; before the first only glue, a word for a value and the property's own words, and none of
:data:`CONDITION`. So a sentence this file does not know is no evidence. :data:`VOID` is the second belt: a negation, a
possibility, a plan, a duty, a condition, an example, a report or a temporary change anywhere in the sentence.
:data:`UNDONE` is read over the whole cited span: what it takes back was not replaced.

AN EFFECTIVE-DATE CUE stands directly before its date, and nothing may end the period it opens.

Every pattern runs on text normalised by ``values.norm_text`` (NFKC, casefolded, single spaces). Each cue has a positive
and near-miss fixtures (tests/unit/graph/conflicts/test_cues.py, which fails on a cue that has none). A change moves
``plane.config_sha``."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "CONDITION",
    "CUE_LANGUAGES",
    "DATE",
    "EFFECTIVE",
    "GLUE",
    "OBJECT",
    "REPLACEMENT",
    "SELF",
    "TAIL",
    "TWO_ENDS",
    "UNDONE",
    "VALUE_NOUN",
    "VOID",
    "ReplacementCue",
    "effective_cues",
    "month_number",
    "replacement_cues",
]

#: where the NEW statement stands: ``before`` the cue ("NEW replaces OLD") or ``after`` it ("OLD was replaced by NEW")
Side = Literal["before", "after"]


@dataclass(frozen=True)
class ReplacementCue:
    id: str
    language: str
    pattern: str
    new_side: Side
    #: a HEADING FORMULA ("Взамен ГОСТ ..."): it names a replaced DOCUMENT, opens its sentence and ends with that name. In
    #: running text the same words mean "instead of", which replaces nothing.
    heading: bool = False

    def regex(self) -> re.Pattern[str]:
        return re.compile(rf"(?<![\w-])(?:{self.pattern})(?![\w-])")


def _r(
    lang: str, name: str, pattern: str, new_side: Side, *, heading: bool = False
) -> ReplacementCue:
    return ReplacementCue(f"{lang}.{name}", lang, pattern, new_side, heading)


REPLACEMENT: Final[tuple[ReplacementCue, ...]] = (
    _r("en", "replaces", r"replaces", "before"),
    _r("en", "supersedes", r"supersedes", "before"),
    _r(
        "en",
        "replaced_by",
        r"(?:is|was|are|were|has been|have been|been) (?:replaced (?:by|with)|superseded by)",
        "after",
    ),
    _r("en", "changed_to", r"(?:was|were|has been|have been) changed to", "after"),
    _r("ru", "zamenyaet", r"заменяет", "before"),
    _r(
        "ru",
        "zamenen_na",
        r"(?:был[аои]? )?(?:заменен|заменён)[аоы]? на|заменяется на",
        "after",
    ),
    _r("ru", "vzamen", r"взамен", "before", heading=True),
    _r("ru", "izmenen_na", r"(?:был[аои]? )?(?:изменен|изменён)[аоы]? на", "after"),
)

#: Words that void a cue of the same sentence. The property's own words and the two values are taken out first.
VOID: Final[dict[str, str]] = {
    "en": r"not(?! more| less| exceed)|never|no(?!\.)|none|nobody|hardly|untrue|false\w*|so that|\w+n't|cannot|neither|nor|"
    # a possibility, a plan, a duty
    r"(?<!\d )may(?! \d)|might|could|can|would|should|shall|must|ought|will|need(?:s|ed)?|to be|"
    r"propos\w+|plan(?:s|ned|ning)?|draft\w*|expect\w*|intend\w*|request\w*|ask(?:s|ed)?|consider\w*|discuss\w*|"
    r"recommend\w*|suggest\w*|advis\w+|reject\w*|refus\w*|den(?:y|ied|ies)|disput\w*|"
    # a condition
    r"if|unless|whether|when|whenever|where|wherever|while|whilst|once|as long as|as soon as|in case|provided|"
    r"providing|subject to|depending|assum\w+|suppos\w+|imagin\w+|hypothe\w+|except\w*|exclud\w*|only|or|either|"
    r"otherwise|instead|"
    # an example, a trial, a report
    r"example|instance|e\.g|sample|simulat\w*|trial|pilot|experiment\w*|according to|claim(?:s|ed)|alleg\w*|"
    r"report(?:s|ed|edly)|say|says|said|states|believ\w*|thinks?|thought|argu\w+|apparently|probabl[ey]|possibl[ey]|"
    r"perhaps|maybe|likely|seem\w*|appear\w*|"
    # for a time, in part, in error, taken back
    r"temporar\w+|provisional\w*|interim|for now|for the time being|until|till|during|briefly|back|again|"
    r"sometimes|often|usually|occasional\w*|partial\w*|partly|almost|nearly|"
    r"wrong\w*|mistak\w*|errors?|erroneous\w*|incorrect\w*|accident\w*|inadvertent\w*|typo\w*|misprint\w*",
    "ru": r"не(?! более| менее| выше| ниже| больше| меньше| превыша)|нет|никогда|никак\w+|нельзя|ни|неверно|"
    r"неправда|ложно|недействител\w+|"
    r"может|могут|мог|могла|могло|могли|можно|возможно|вероятно|видимо|якобы|бы|чтобы|будет|будут|"
    r"предлага\w+|предложен\w*|планиру\w+|планирова\w+|предполага\w+|проект\w*|намечен\w*|"
    r"долж(?:ен|на|но|ны)|следует|необходимо|нужно|надо|требу\w+|рекоменд\w+|совету\w+|просьб\w+|просит|"
    r"если|когда|при|пока|где|в случае|при условии|допустим|предположим|предположительно|пусть|условно|"
    r"кроме|исключ\w+|только|лишь|либо|или|ли|иначе|вместо|"
    r"например|пример\w*|эксперимент\w*|опытн\w+|проб\w+|по данным|по словам|по мнению|согласно|сообща\w+|"
    r"утвержда\w+|счита\w+|говор\w+|заявл\w+|"
    r"временно|временн\w+|до|пока что|на время|частично|отчасти|иногда|обычно|часто|почти|снова|обратно|вновь|"
    r"ошибочно|ошибочн\w+|ошибк\w+|неправильно|случайно|опечатк\w+|отклон\w+|отказ\w+|отверг\w+",
}

#: Words that take a replacement or a period back, or make the whole span an example, anywhere in the cited span.
UNDONE: Final[dict[str, str]] = {
    "en": r"no longer|withdr[ae]wn?|withdrawal|revok\w+|revert\w*|reinstat\w+|restored?|rescind\w*|repeal\w*|"
    r"cancel\w*|annul\w*|expir\w+|laps\w+|undone|revers\w+|overturn\w*|suspend\w*|abolish\w*|ceased?|ceases|"
    r"changed back|back to|discontinu\w+|terminat\w+|example|e\.g|for instance|hypothe\w+",
    "ru": r"отмен\w+|отозван\w*|восстан\w+|возвра\w+|верну\w+|истек\w*|истёк\w*|истеч\w+|утрат\w+|прекра\w+|"
    r"приостан\w+|аннулир\w+|упраздн\w+|больше не|например|пример",
}

#: The words that name a value as such.
VALUE_NOUN: Final[dict[str, str]] = {
    "en": r"value|limit|figure|rating|requirement|level|threshold|maximum|minimum|max|min",
    "ru": r"значени\w+|предел\w*|показател\w+|величин\w+|норм[ауы]|норматив\w*|лимит\w*|уров\w+|максимум\w*|минимум\w*",
}

#: The two ends of a range: a sentence that names both speaks of two properties.
TWO_ENDS: Final[dict[str, tuple[str, str]]] = {
    "en": (r"max|maximum|upper|highest", r"min|minimum|lower|lowest"),
    "ru": (r"макс|максим\w+|верхн\w+|наибольш\w+", r"мин|миним\w+|нижн\w+|наименьш\w+"),
}

#: The words that may stand between a value and its cue, besides the property's own words and punctuation.
GLUE: Final[dict[str, str]] = {
    "en": r"the|a|an|this|that|which|it|and|so|now|hereby|therefore|thereby|of|"
    r"old|previous(?:ly)?|former(?:ly)?|earlier|original|existing|prior|superseded|valid|current|new|"
    r"permissible|allowable|permitted|stated|specified|given|set|is|are|" + VALUE_NOUN["en"],
    "ru": r"это|этот|эта|эту|данн\w{2,3}|котор\w{2,3}|и|теперь|настоящим|он|она|оно|"
    r"прежн\w+|старо\w+|стар(?:ый|ая|ую)|предыдущ\w+|ранее|действовавш\w+|установленн\w+|указанн\w+|бывш\w+|"
    r"исходн\w+|составляет|рав(?:ен|на|но)|допустим(?:ый|ая|ое)|нов\w{2,3}|максимальн\w+|минимальн\w+|предельн\w+|"
    + VALUE_NOUN["ru"],
}

#: Words that make what stands BEFORE the first value a condition of the replacement ("At 20 °C the limit of ...").
CONDITION: Final[dict[str, str]] = {
    "en": r"in|for|at|under|with|within|without|on|above|below|by|from|to|between|per|after|before|upon|using|inside|"
    r"outside|over|as|than|through|into|against|among|case|variant|option|mode",
    "ru": r"в|во|на|для|под|с|со|у|без|между|от|после|перед|по|из|над|свыше|через|внутри|вне|о|об|к|ко|вариант\w*|"
    r"режим\w*|случа\w+",
}

_MONTHS: Final[dict[str, str]] = {
    "en": "january february march april may june july august september october november december",
    "ru": "января февраля марта апреля мая июня июля августа сентября октября ноября декабря",
}
_MONTH_OF: Final[dict[str, dict[str, int]]] = {
    lang: {w: i for i, w in enumerate(names.split(), start=1)} for lang, names in _MONTHS.items()
}

#: A written date, as ``evidence`` parses it.
DATE: Final[dict[str, str]] = {
    "en": r"(?:(?:19|20)\d{2}-\d{2}(?:-\d{2})?|\d{1,2}[./]\d{1,2}[./]\d{4}"
    rf"|(?:\d{{1,2}}(?:st|nd|rd|th)? (?:of )?)?(?:{_MONTHS['en'].replace(' ', '|')})(?: \d{{1,2}}(?:st|nd|rd|th)?,?)? \d{{4}}"
    r"|(?:19|20)\d{2})(?![\w-])",
    "ru": r"(?:(?:19|20)\d{2}-\d{2}(?:-\d{2})?|\d{1,2}[./]\d{1,2}[./]\d{4}"
    rf"|(?:\d{{1,2}} )?(?:{_MONTHS['ru'].replace(' ', '|')}) \d{{4}}"
    r"|(?:19|20)\d{2})(?![\w-])(?: (?:г\.?|год[ау]?)(?!\w))?",
}

#: A state of THIS document. Not another document: what "standard X" or "the manual" replaced says nothing of the two facts.
_PAPER: Final[dict[str, str]] = {
    "en": r"(?:(?:previous|earlier|former|old|last|first|second|third|current|\d{4}|\d{1,2}(?:st|nd|rd|th)) ){0,2}"
    r"(?:revision|rev\.?|version|edition|amendment|issue)"
    r"(?: (?:no\.? ?)?[\w.\-/]*\d[\w.\-/]*)?",
    "ru": r"(?:(?:прежн\w+|предыдущ\w+|стар\w{2,3}|нов\w{2,3}|\d{4}|\d{1,2}-\w{1,3}) ){0,2}"
    r"(?:редакци\w+|верси\w+|издани\w+|изменени\w+)"
    r"(?: (?:№ ?|no ?)?[\w.\-/]*\d[\w.\-/]*)?",
}
#: What may follow the last value: WHERE or WHEN the replacement was made, no condition. Also the one thing that may
#: open the sentence before everything else ("In revision 3 the limit of ...").
TAIL: Final[dict[str, str]] = {
    "en": r"(?:(?:as )?(?:stated|given|specified|set|found|published) )?"
    rf"(?:(?:in|on|by|since|from|as of|of|with) )?(?:the )?(?:{_PAPER['en']}|{DATE['en']})",
    "ru": rf"(?:(?:в|с|от|из) )?(?:{_PAPER['ru']}|{DATE['ru']})",
}

#: What a document calls ITSELF: S-b's second arm reads a replacement of a whole document only where the sentence's
#: subject is the document that says it (a third document reporting one is no evidence about its own facts).
SELF: Final[dict[str, str]] = {
    "en": r"this (?:document|standard|edition|version|revision|specification|regulation|policy|guideline|manual|"
    r"report|order|procedure)",
    "ru": r"(?:настоящ(?:ий|ая|ее|ие)|данн(?:ый|ая|ое)) (?:документ|стандарт|редакция|издание|версия|регламент|"
    r"приказ|инструкция|положение|руководство)",
}
#: The word that may stand between a cue and the name of the document it replaces.
OBJECT: Final[dict[str, str]] = {
    "en": r"(?:the )?(?:standard|document|edition|version|specification|manual|report|order)",
    "ru": r"(?:стандарт|документ|приказ|инструкцию|издание|руководство)",
}

#: An effective-date cue, directly before its date.
EFFECTIVE: Final[dict[str, tuple[tuple[str, str], ...]]] = {
    "en": (
        ("en.effective", r"effective(?: from| as of| on| since)?|with effect from"),
        ("en.in_force", r"(?:in force|valid|applicable) (?:from|since|as of)"),
        ("en.as_of", r"(?:enters?|entered|came|comes) into (?:force|effect) on"),
    ),
    "ru": (
        ("ru.dejstvuet_s", r"действует с|действует начиная с|действителен с|действительна с"),
        (
            "ru.vstupaet",
            r"вступает в силу с|вступил[аои]? в силу с|вступает в силу|вступил[аои]? в силу",
        ),
        (
            "ru.vvoditsya",
            r"вводится в действие с|введен[аоы]? в действие с|введён[аоы]? в действие с",
        ),
    ),
}
#: After one of these a bare YEAR may stand ("effective from 2024"); "effective 2000 hours" is no date.
BEFORE_A_YEAR: Final[dict[str, str]] = {"en": r"(?:from|since|as of|on)", "ru": r"с"}
#: Words that say the period named has ended or has an end ("the former limit of 55 bar"), anywhere in the cited span.
PERIOD_ENDS: Final[dict[str, str]] = {
    "en": r"until|till|thru|through(?= (?:\d|the end|(?:early|mid|late)\b|"
    + _MONTHS["en"].replace(" ", "|")
    + r"))|ended|ends|end date|"
    r"(?:was|were|had been) (?:\w+ )?(?:valid|effective|in force|applicable)|formerly|previous(?:ly)?|"
    r"former|old|earlier|original|prior|superseded|replaced|obsolete|"
    r"for (?:a |an |the |one |two |three |four |five |six |nine |twelve |\d+ )?(?:next |period|further )?"
    r"(?:days?|weeks?|months?|years?|seasons?|quarters?|period)",
    "ru": r"по(?= (?:\d|конец|начало|"
    + _MONTHS["ru"].replace(" ", "|")
    + r"))|до|сроком|на срок|в течение|на период|действовал\w*|действовавш\w+|ранее|прежде|прежн\w+|стар(?:ый|ая|ое|ого|ую)|предыдущ\w+|бывш\w+|"
    r"исходн\w+|на \d+ (?:дн\w+|недел\w+|месяц\w*|лет|год\w*)",
}
#: What may stand right after the date of an effective-date cue, besides the end or a mark of punctuation.
AFTER_A_DATE: Final[dict[str, str]] = {
    "en": r"onwards?|inclusive|and|the|this",
    "ru": r"г\.?|год|года|году|включительно|и|это",
}

CUE_LANGUAGES: Final = tuple(sorted(VOID))


def month_number(language: str, word: str) -> int | None:
    return _MONTH_OF.get(language, {}).get(word)


def replacement_cues(language: str) -> tuple[ReplacementCue, ...]:
    return tuple(c for c in REPLACEMENT if c.language == language)


def effective_cues(language: str) -> tuple[tuple[str, str], ...]:
    return EFFECTIVE.get(language, ())
