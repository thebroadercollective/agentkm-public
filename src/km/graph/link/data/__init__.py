"""THE CLOSED PER-LANGUAGE LISTS of the candidate generators (lane L3b; DESIGN-KG r1.6 1.5.3, K-R13, 6.4 N-5).

WHERE THE WORDS COME FROM: ordinary vocabulary of each language (dictionary words, abbreviations of legal forms and of
language names), written without the corpus. None was taken from a stored document (LANE.09). The zero-model replay
over the stored surfaces (both directions, counts only: CRITERION.txt and the report of this lane) could only take an
entry OUT; :data:`TAKEN_OUT` names what it took.

WHAT A LIST MAY DO: make a CANDIDATE pair, never a join. WHERE A LANGUAGE HAS NO LIST THE RULE DOES NOT FIRE (K-R13): ar,
ja, bg, sd, kk and the codes 'mixed' and 'und' have none, their cells being off (R-147-46 rows 3, 4).

Entries are written as a person writes them; every consumer folds them as it folds the names it reads
(km.graph.link.generators.names). A change of a list is a code change with the replay run again."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

__all__ = [
    "ACRONYM_SKIP",
    "CONNECTORS",
    "FILE_LANGUAGE_MARKS",
    "GLOSS_TAGS",
    "LEGAL_FORMS",
    "LIST_LANGUAGES",
    "ORDINAL_WORDS",
    "RENAME_CUES",
    "SHORT_FORM_CUES",
    "TAKEN_OUT",
    "TYPE_WORDS",
    "VERSION_WORDS",
    "coarse_type_of",
]

Words = tuple[str, ...]


def _ro[V](d: dict[str, V]) -> Mapping[str, V]:
    return MappingProxyType(d)


#: The languages with lists: those with a merge cell that can be on.
LIST_LANGUAGES: Final[Words] = ("en", "ru", "zh", "fa", "es", "de", "pt", "it", "fr", "ca", "eu")

# --------------------------------------------------------------------------------------------- type words (G-LOOSE, I-1)

#: Legal forms, written alike in any language's documents: {form: its class}. Two names that each carry a legal form are
#: loose variants only under the SAME class (Ltd / Limited, never Ltd / Inc: a parent and its subsidiary, X-2).
LEGAL_FORMS: Final[Mapping[str, str]] = _ro(
    {
        "inc": "inc",
        "incorporated": "inc",
        "corp": "corp",
        "corporation": "corp",
        "ltd": "ltd",
        "limited": "ltd",
        "co ltd": "co ltd",
        "company limited": "co ltd",
        "llc": "llc",
        "llp": "llp",
        "plc": "plc",
        "gmbh": "gmbh",
        "ag": "ag",
        "kg": "kg",
        "sa": "sa",
        "srl": "srl",
        "sarl": "sarl",
        "spa": "spa",
        "nv": "nv",
        "bv": "bv",
        "oy": "oy",
        "ab": "ab",
        "ооо": "ооо",
        "оао": "оао",
        "зао": "зао",
        "пао": "пао",
        "ао": "ао",
        "гуп": "гуп",
        "фгуп": "фгуп",
        "有限公司": "有限公司",
        "股份有限公司": "股份有限公司",
        "有限责任公司": "有限责任公司",
    }
)

#: {language: {class: words}}. A word is dropped at the START or the END of a name, once. Words that tell two things of
#: one name apart (state, province, region, group, holding, university ...) are left out on purpose: a candidate that
#: rests on them is a whole and its part more often than a variant (X-2).
TYPE_WORDS: Final[Mapping[str, Mapping[str, Words]]] = _ro(
    {
        "en": _ro(
            {
                "article": ("the",),
                "company": ("company",),
                "city": ("city of", "city", "town of", "town"),
                "water": ("river", "lake"),
                "height": ("mount", "mt"),
                "island": ("island of", "island"),
                "title": ("mr", "mrs", "ms", "dr", "prof", "professor", "sir"),
                "project": ("project", "program", "programme"),
                "product": ("model", "software", "platform", "framework", "operating system"),
                "standard": ("standard", "protocol"),
            }
        ),
        "ru": _ro(
            {
                "company": ("компания", "фирма", "корпорация", "концерн"),
                "city": ("город", "г"),
                "water": ("река", "озеро", "р", "оз"),
                "height": ("гора", "вулкан"),
                "island": ("остров", "о-в"),
                "village": ("село", "деревня", "поселок", "посёлок"),
                "title": ("господин", "госпожа", "доктор", "профессор", "проф", "академик"),
                "project": ("проект", "программа"),
                "product": ("модель", "система", "платформа", "программное обеспечение"),
                "standard": ("стандарт", "протокол"),
            }
        ),
        "zh": _ro(
            {
                "company": ("公司", "集团公司"),
                "city": ("市",),
                "province": ("省",),
                "county": ("县",),
                "township": ("镇",),
                "village": ("村",),
                "title": ("先生", "女士", "博士", "教授"),
                "project": ("项目", "工程", "计划"),
                "product": ("系统", "软件", "平台"),
                "standard": ("标准", "协议"),
            }
        ),
        # NEEDS NATIVE CHECK (fa)
        "fa": _ro(
            {
                "company": ("شرکت",),
                "city": ("شهر",),
                "water": ("رودخانه", "رود", "دریاچه"),
                "height": ("کوه",),
                "island": ("جزیره",),
                "village": ("روستای",),
                "title": ("آقای", "خانم", "دکتر", "مهندس", "پروفسور"),
                "project": ("پروژه", "برنامه", "طرح"),
                "product": ("مدل", "سامانه", "سیستم", "نرم‌افزار"),
                "standard": ("استاندارد", "پروتکل"),
            }
        ),
        "es": _ro(
            {
                "article": ("el", "la", "los", "las"),
                "company": ("empresa", "compañía"),
                "city": ("ciudad de", "ciudad", "municipio de"),
                "water": ("río", "lago"),
                "height": ("monte",),
                "island": ("isla de", "isla"),
                "title": ("sr", "sra", "dr", "dra", "don", "doña", "profesor", "profesora"),
                "project": ("proyecto", "programa"),
                "product": ("modelo", "software", "sistema"),
                "standard": ("norma", "protocolo"),
            }
        ),
        "de": _ro(
            {
                "article": ("der", "die", "das"),
                "company": ("firma",),
                "city": ("stadt",),
                "water": ("fluss",),
                "height": ("berg",),
                "island": ("insel",),
                "title": ("herr", "frau", "dr", "prof", "professor"),
                "project": ("projekt", "programm"),
                "product": ("modell", "software", "system"),
                "standard": ("norm", "standard", "protokoll"),
            }
        ),
        "pt": _ro(
            {
                "article": ("os", "as"),
                "company": ("empresa", "companhia"),
                "city": ("cidade de", "cidade", "município de"),
                "water": ("rio", "lago"),
                "height": ("monte",),
                "island": ("ilha de", "ilha"),
                "title": ("sr", "sra", "dr", "dra", "professor", "professora"),
                "project": ("projeto", "programa"),
                "product": ("modelo", "software", "sistema"),
                "standard": ("norma", "protocolo"),
            }
        ),
        "it": _ro(
            {
                "article": ("il", "lo", "la", "gli", "le"),
                "company": ("azienda", "società"),
                "city": ("città di", "città", "comune di"),
                "water": ("fiume", "lago"),
                "height": ("monte",),
                "island": ("isola di", "isola"),
                "title": ("signor", "signora", "dott", "dottor", "prof", "professor"),
                "project": ("progetto", "programma"),
                "product": ("modello", "software", "sistema"),
                "standard": ("norma", "protocollo"),
            }
        ),
        "fr": _ro(
            {
                "article": ("le", "la", "les", "l"),
                "company": ("société", "entreprise", "compagnie"),
                "city": ("ville de", "ville", "commune de"),
                "water": ("fleuve", "rivière", "lac"),
                "height": ("mont",),
                "island": ("île de", "île"),
                "title": ("mme", "dr", "pr", "professeur"),
                "project": ("projet", "programme"),
                "product": ("modèle", "logiciel", "système"),
                "standard": ("norme", "protocole"),
            }
        ),
        "ca": _ro(
            {
                "article": ("el", "la", "els", "les", "l"),
                "company": ("empresa", "companyia"),
                "city": ("ciutat de", "ciutat", "municipi de"),
                "water": ("riu", "llac"),
                "height": ("mont",),
                "island": ("illa de", "illa"),
                "title": ("sr", "sra", "dr", "dra", "professor", "professora"),
                "project": ("projecte", "programa"),
                "product": ("model", "programari", "sistema"),
                "standard": ("norma", "protocol"),
            }
        ),
        "eu": _ro(
            {
                "company": ("enpresa",),
                "city": ("hiria", "udalerria"),
                "water": ("ibaia", "aintzira"),
                "height": ("mendia",),
                "island": ("uhartea",),
                "project": ("proiektua", "programa"),
                "product": ("eredua", "sistema"),
                "standard": ("araua", "protokoloa"),
            }
        ),
    }
)

#: What a dropped leading type word may leave behind at the front of the name ("city of X", "ville de X"): dropped too.
CONNECTORS: Final[Mapping[str, Words]] = _ro(
    {
        "en": ("of",),
        "es": ("de", "del"),
        "de": ("von",),
        "pt": ("de", "do", "da"),
        "it": ("di", "del", "della"),
        "fr": ("de", "du", "des", "d"),
        "ca": ("de", "del", "d"),
    }
)

# ------------------------------------------------------------------------------------------------- acronyms (G-ACRO, I-5)

#: Words an acronym leaves out.
ACRONYM_SKIP: Final[Mapping[str, Words]] = _ro(
    {
        "en": ("of", "the", "and", "for", "in", "on", "to", "a", "an", "at", "by", "with"),
        "ru": ("и", "в", "по", "на", "о", "об", "с", "для", "при", "от", "к", "из"),
        # NEEDS NATIVE CHECK (fa)
        "fa": ("و", "در", "از", "به", "برای"),
        "es": ("de", "del", "la", "el", "los", "las", "y", "e", "en", "para", "por"),
        "de": ("der", "die", "das", "des", "und", "für", "von", "im", "in", "zur", "zum"),
        "pt": ("de", "do", "da", "dos", "das", "e", "em", "para", "por"),
        "it": ("di", "del", "della", "dei", "delle", "e", "per", "la", "il", "in"),
        "fr": ("de", "du", "des", "la", "le", "les", "et", "pour", "en", "l", "d"),
        "ca": ("de", "del", "la", "el", "els", "les", "i", "per", "en", "l", "d"),
        "eu": ("eta",),
    }
)

#: What may stand between a name and the short form it introduces ("hereinafter", "abbreviated").
SHORT_FORM_CUES: Final[Mapping[str, Words]] = _ro(
    {
        "en": ("hereinafter", "hereafter", "abbreviated", "abbreviated as", "abbreviated to"),
        "ru": ("далее", "сокращенно", "сокращённо", "сокр", "аббревиатура"),
        "zh": ("简称", "以下简称", "下称", "缩写", "缩写为"),
        # NEEDS NATIVE CHECK (fa)
        "fa": ("به اختصار", "اختصاراً", "اختصارا", "مخفف"),
        "es": ("en adelante", "en lo sucesivo", "abreviado", "abreviada", "siglas"),
        "de": ("im folgenden", "nachfolgend", "abgekürzt", "kurz"),
        "pt": ("doravante", "abreviado", "abreviada", "sigla"),
        "it": ("di seguito", "abbreviato", "abbreviata", "in sigla"),
        "fr": ("ci-après", "abrégé", "abrégée", "en abrégé", "sigle"),
        "ca": ("d'ara endavant", "abreujat", "abreujada", "sigles"),
        "eu": ("laburtuta", "aurrerantzean"),
    }
)

# --------------------------------------------------------------------------------------------------- glosses (G-GLOSS, I-3)

#: What may stand in the bracket before the other-script form: the name of its language, or "in" that language.
GLOSS_TAGS: Final[Mapping[str, Words]] = _ro(
    {
        "en": (
            "russian",
            "in russian",
            "chinese",
            "in chinese",
            "simplified chinese",
            "traditional chinese",
            "persian",
            "in persian",
            "farsi",
            "arabic",
            "romanized",
            "pinyin",
        ),
        "ru": (
            "англ",
            "от англ",
            "английский",
            "по-английски",
            "кит",
            "перс",
            "нем",
            "фр",
            "исп",
            "ит",
            "лат",
            "араб",
        ),
        "zh": (
            "英语",
            "英文",
            "英文名",
            "英",
            "俄语",
            "俄文",
            "波斯语",
            "法语",
            "德语",
            "拉丁语",
            "外文名",
        ),
        # NEEDS NATIVE CHECK (fa)
        "fa": (
            "انگلیسی",
            "به انگلیسی",
            "روسی",
            "به روسی",
            "چینی",
            "به چینی",
            "فرانسوی",
            "به فرانسوی",
            "آلمانی",
            "به آلمانی",
            "لاتین",
            "به لاتین",
        ),
        "es": ("en inglés", "inglés", "en ruso", "ruso", "en chino", "chino", "en persa", "persa"),
        "de": ("engl", "englisch", "russ", "russisch", "chin", "chinesisch", "pers", "persisch"),
        "pt": (
            "em inglês",
            "inglês",
            "em russo",
            "russo",
            "em chinês",
            "chinês",
            "em persa",
            "persa",
        ),
        "it": ("in inglese", "inglese", "in russo", "russo", "in cinese", "cinese", "in persiano"),
        "fr": ("en anglais", "anglais", "en russe", "russe", "en chinois", "chinois", "en persan"),
        "ca": ("en anglès", "anglès", "en rus", "rus", "en xinès", "xinès", "en persa"),
        "eu": ("ingelesez", "errusieraz", "txineraz", "persieraz"),
    }
)

# ------------------------------------------------------------------------------------------------- renames (G-RENAME, I-7)

#: A stated link between a former and a later name (R-147-35: never inferred), standing BETWEEN the two names.
RENAME_CUES: Final[Mapping[str, Words]] = _ro(
    {
        "en": (
            "formerly",
            "formerly known as",
            "previously known as",
            "previously called",
            "previously named",
            "originally named",
            "originally called",
            "renamed",
            "now known as",
            "now called",
            "changed its name to",
            "née",
        ),
        "ru": (
            "ранее",
            "бывший",
            "бывшая",
            "бывшее",
            "бывш",
            "прежнее название",
            "прежнее наименование",
            "старое название",
            "переименован",
            "переименована",
            "переименовано",
            "ныне",
            "урождённая",
            "урожденная",
        ),
        "zh": (
            "原名",
            "曾用名",
            "旧名",
            "旧称",
            "原称",
            "曾称",
            "前身为",
            "前身是",
            "更名为",
            "改名为",
            "改称",
            "现名",
            "现称",
        ),
        # NEEDS NATIVE CHECK (fa)
        "fa": (
            "سابقاً",
            "سابقا",
            "نام سابق",
            "نام پیشین",
            "نام قدیم",
            "با نام سابق",
            "تغییر نام",
        ),
        "es": (
            "antes llamado",
            "antes llamada",
            "anteriormente",
            "antiguamente",
            "antiguo nombre",
            "renombrado",
            "renombrada",
            "rebautizado",
            "rebautizada",
            "pasó a llamarse",
            "cambió su nombre a",
        ),
        "de": (
            "ehemals",
            "vormals",
            "früher",
            "früher bekannt als",
            "umbenannt",
            "geborene",
            "geb",
        ),
        "pt": (
            "antes chamado",
            "antes chamada",
            "anteriormente",
            "antigamente",
            "antigo nome",
            "renomeado",
            "renomeada",
            "rebatizado",
            "rebatizada",
            "passou a chamar-se",
            "passou a se chamar",
        ),
        "it": (
            "precedentemente",
            "in precedenza",
            "un tempo",
            "ex",
            "rinominato",
            "rinominata",
            "ribattezzato",
            "ribattezzata",
            "cambiò nome in",
        ),
        "fr": (
            "anciennement",
            "auparavant",
            "autrefois",
            "précédemment",
            "rebaptisé",
            "rebaptisée",
            "renommé",
            "renommée",
        ),
        "ca": (
            "abans anomenat",
            "abans anomenada",
            "anteriorment",
            "antigament",
            "rebatejat",
            "rebatejada",
            "reanomenat",
            "reanomenada",
        ),
        "eu": ("lehenago", "izena aldatu"),
    }
)

# --------------------------------------------------------------------------------------- version references (G-VERSION, I-5)

#: The words of THE VERSION RULE (1.4 R-N1; KG-REQ 3.5): a reference [word + ordinal] beside a named parent.
VERSION_WORDS: Final[Mapping[str, Words]] = _ro(
    {
        "en": (
            "version",
            "ver",
            "v",
            "release",
            "edition",
            "ed",
            "revision",
            "rev",
            "generation",
            "gen",
        ),
        "ru": ("версия", "версии", "редакция", "издание", "выпуск", "ревизия", "поколение"),
        "zh": ("版", "版本", "修订版", "代"),
        # NEEDS NATIVE CHECK (fa)
        "fa": ("نسخه", "ویرایش", "نسل"),
        "es": ("versión", "edición", "revisión", "generación"),
        "de": ("version", "ausgabe", "auflage", "revision", "generation"),
        "pt": ("versão", "edição", "revisão", "geração"),
        "it": ("versione", "edizione", "revisione", "generazione"),
        "fr": ("version", "édition", "révision", "génération"),
        "ca": ("versió", "edició", "revisió", "generació"),
        "eu": ("bertsioa", "edizioa", "belaunaldia"),
    }
)
#: Ordinals written out, first to tenth, where the reference is usually written so.
ORDINAL_WORDS: Final[Mapping[str, Words]] = _ro(
    {
        "en": (
            "first",
            "second",
            "third",
            "fourth",
            "fifth",
            "sixth",
            "seventh",
            "eighth",
            "ninth",
            "tenth",
        ),
        "ru": (
            "первое",
            "второе",
            "третье",
            "четвертое",
            "пятое",
            "первая",
            "вторая",
            "третья",
            "четвертая",
            "пятая",
        ),
    }
)

# ------------------------------------------------------------------------------------------- document families (G-FAMILY, I-6)

#: A language mark in a file name ("report_en.pdf", "report.ru.docx"): {mark: language}. One whole token of the name.
FILE_LANGUAGE_MARKS: Final[Mapping[str, str]] = _ro(
    {
        "en": "en",
        "eng": "en",
        "english": "en",
        "ru": "ru",
        "rus": "ru",
        "russian": "ru",
        "рус": "ru",
        "русский": "ru",
        "zh": "zh",
        "cn": "zh",
        "chi": "zh",
        "zho": "zh",
        "chinese": "zh",
        "中文": "zh",
        "fa": "fa",
        "fas": "fa",
        "farsi": "fa",
        "persian": "fa",
        "فارسی": "fa",
        "es": "es",
        "spa": "es",
        "spanish": "es",
        "de": "de",
        "deu": "de",
        "ger": "de",
        "german": "de",
        "pt": "pt",
        "por": "pt",
        "portuguese": "pt",
        "it": "it",
        "ita": "it",
        "italian": "it",
        "fr": "fr",
        "fra": "fr",
        "french": "fr",
        "ca": "ca",
        "cat": "ca",
        "catalan": "ca",
        "eu": "eu",
        "eus": "eu",
        "basque": "eu",
    }
)

# -------------------------------------------------------------------------------------------------- the ten extraction types

_TYPES: Final = (
    "person",
    "organization",
    "place",
    "document",
    "standard",
    "product",
    "system",
    "event",
    "project",
    "concept",
)
#: entities.entity_type is free text; only these words of it name one of the ten for a rule (a row with marked mentions
#: is read by its marks, never by this).
_TYPE_WORD: Final[Mapping[str, str]] = _ro(
    {
        **{t: t for t in _TYPES},
        "organisation": "organization",
        "author": "person",
        "researcher": "person",
        "scientist": "person",
        "report": "document",
        "article": "document",
        "paper": "document",
        "book": "document",
        "publication": "document",
        "law": "document",
        "regulation": "document",
        "contract": "document",
        "specification": "standard",
    }
)


def coarse_type_of(entity_type: str | None) -> str | None:
    """The extraction type an entity_type names, or ``None``: an unknown word gives a rule nothing to fire on."""
    return _TYPE_WORD.get((entity_type or "").strip().casefold())


#: What the replay took out, {list: {language: entries}}: kept here so that nobody adds one back unread.
TAKEN_OUT: Final[Mapping[str, Mapping[str, Words]]] = _ro({})
