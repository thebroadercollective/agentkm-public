"""The breadth matrix of DESIGN Rev 6 section 2: LEVELS, the per-language tables, the P rows, the M rows and the
closed list of client literals. Copied from the design's probes/rev5/coverage_r5.py (2.1: "the build copies them
into eval/tools/eml_synth/spec.py"); coverage.py runs the structured per-group check over these tables."""

from __future__ import annotations

from typing import Any

GROUPS = ["en", "ru", "zh", "es", "fa", "other"]
OTHER = ["ar", "de", "fr", "pt", "it"]
LANGS = ["en", "ru", "zh", "es", "fa", *OTHER]
GROUP_OF_LANGUAGE = {
    "en": "en", "ru": "ru", "zh": "zh", "es": "es", "fa": "fa",
    "de": "other", "fr": "other", "ar": "other", "it": "other", "pt": "other",
}  # fmt: skip

LEGACY: dict[str, list[str]] = {
    "en": ["us-ascii"],
    "ru": ["windows-1251", "koi8-r"],
    "zh": ["gb2312", "gbk", "gb18030"],
    "es": ["iso-8859-1", "iso-8859-15", "windows-1252"],
    "fa": ["windows-1256"],
    "ar": ["windows-1256", "iso-8859-6"],
    "de": ["iso-8859-1", "iso-8859-15", "windows-1252"],
    "fr": ["iso-8859-1", "iso-8859-15", "windows-1252"],
    "pt": ["iso-8859-1", "iso-8859-15", "windows-1252"],
    "it": ["iso-8859-1", "iso-8859-15", "windows-1252"],
}
BASE_CLIENTS = ["gmail", "gmail-html-top-posted", "outlook-header-block", "apple", "thunderbird"]
WEBMAIL: dict[str, list[str]] = {
    "en": ["outlook-ios-underscore"],
    "ru": ["gmail-ru", "yandex", "mailru", "outlook-ru-data-komu", "outlook-ru-otpravleno"],
    "zh": ["qq-foxmail", "163"],
}
LEVELS: dict[str, list[str]] = {
    "D1": ["S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10", "S11", "S12", "S13", "S14"],
    "D2": ["7bit", "8bit", "quoted-printable", "base64", "2047-B", "2047-Q", "2231-filename",
           "flowed-delsp-no", "flowed-delsp-yes"],
    "D3": ["utf-8", "legacy(per language)", "mislabel-superset", "undeclared-8bit", "double-utf8",
           "meta-only-charset", "unknown-real-label", "mixed-charsets-in-message"],
    "D4": ["pdf", "docx", "xlsx", "pptx", "txt", "html", "png-logo", "jpg-photo", "gif-signature", "heic", "tif",
           "rtf", "odt", "unnamed-part", "long-or-hostile-name", "csv", "ics", "zip", "winmail.dat", "p7s",
           "xls-legacy-office"],
    "D5": ["new", "top-posted", "interleaved", "bottom-posted", "short-reply", "chain-3", "chain-6+",
           "inline-forward", "attached-forward", "forward-of-forward", "unmarked-quote(verbatim)", "mixed-language",
           "duplicate-copy", "fresh-text-looks-like-marker"],
    "D6": ["base clients per language: " + ", ".join(BASE_CLIENTS), "outlook-separator", "outlook-underscore",
           "outlook-owa-divRplyFwdMsg", "outlook-word-html", "webmail(per language)"],
    "D7": ["language(per group; Other per language)"],
    "D8": ["formal", "informal", "automated"],
    "D9": ["none", "dash-dash", "disclaimer-own-language", "disclaimer-foreign-language", "mobile-footer"],
}  # fmt: skip
H_ONLY = {
    ("D3", "unknown-real-label"): "fails the whole message (EML-C7); H carries the ten labels of r3"
}

#: 3.3 / 3.9 (I4): the closed list of fixed client wording; carries no fact.
CLIENT_LITERALS = frozenset(
    {"Gmail", "Outlook", "iPhone", "iPad", "Android", "Thunderbird", "Yandex", "Mail.ru", "QQ", "Foxmail", "163",
     "Apple Mail"}
)  # fmt: skip

REPLY_ROWS = ["P07", "P08", "P09", "P11", "P14", "P15"]
OTHER_SPLIT: dict[str, list[str]] = {
    "de": ["P01", "P07", "P15"],
    "fr": ["P03", "P08", "P05"],
    "ar": ["P02", "P09", "P10"],
    "it": ["P06", "P14", "P12"],
    "pt": ["P13", "P11", "P04"],
}


def p_rows(lang: str) -> dict[str, dict[str, Any]]:
    """The fifteen P rows with their level tags for a message of language ``lang`` (2.2)."""
    cl8 = ["outlook-header-block", "outlook-owa-divRplyFwdMsg"] + (
        ["outlook-ru-data-komu"] if lang == "ru" else []
    )
    p02_d2 = [
        "7bit" if lang == "en" else "8bit",
        "2047-Q",
        "flowed-delsp-yes" if lang == "zh" else "flowed-delsp-no",
    ]
    return {
        "P01": dict(D1=["S1"], D2=["8bit"], D3=["utf-8"], D5=["new"], D8=["formal"],
                    D9=["dash-dash", "disclaimer-own-language"]),
        "P02": dict(D1=["S1"], D2=p02_d2, D3=["legacy:" + LEGACY[lang][0]], D5=["new"], D8=["informal"], D9=["none"]),
        "P03": dict(D1=["S2"], D2=["base64", "2047-B"], D3=["utf-8"], D5=["new"], D8=["formal"], D9=["none"]),
        "P04": dict(D1=["S3"], D2=["quoted-printable"], D3=["utf-8"], D5=["new"], D8=["automated"],
                    D9=["disclaimer-own-language"]),
        "P05": dict(D1=["S4"], D2=["base64"], D3=["utf-8"], D4=["png-logo"], D5=["new"], D8=["automated"],
                    D9=["none"]),
        "P06": dict(D1=["S5"], D2=["8bit", "2231-filename"], D3=["utf-8"], D4=["docx", "xlsx"], D5=["new"],
                    D8=["formal"], D9=["dash-dash"]),
        "P07": dict(D1=["S2"], D2=["quoted-printable"], D3=["utf-8"], D5=["top-posted"],
                    D6=["gmail-html-top-posted"], D8=["informal"], D9=["none"], anc="P01"),
        "P08": dict(D1=["S2"], D2=["base64"], D3=["utf-8"], D5=["unmarked-quote(verbatim)", "top-posted"], D6=cl8,
                    D8=["formal"], D9=["disclaimer-own-language"], anc="P03"),
        "P09": dict(D1=["S1"], D2=["8bit"], D3=["utf-8"], D5=["interleaved"], D6=["thunderbird"], D8=["informal"],
                    D9=["dash-dash"], anc="P02"),
        "P10": dict(D1=["S7", "S5"], D2=["base64"], D3=["utf-8"], D4=["pdf"], D5=["attached-forward"],
                    D8=["formal"], D9=["none"]),
        "P11": dict(D1=["S6"], D2=["quoted-printable"], D3=["utf-8"], D4=["jpg-photo"], D5=["chain-3"],
                    D6=["apple"], D8=["informal"], D9=["mobile-footer"], anc=None),
        "P12": dict(D1=["S8", "S10"], D2=["7bit" if lang == "en" else "quoted-printable"], D3=["utf-8"],
                    D5=["inline-forward"], D8=["formal"], D9=["none"]),
        "P13": dict(D1=["S5"], D2=["base64"], D3=["utf-8"], D4=["pptx", "txt", "html"], D5=["new"], D8=["formal"],
                    D9=["none"]),
        "P14": dict(D1=["S1"], D2=["8bit"], D3=["utf-8"], D5=["short-reply", "top-posted"], D6=["gmail"],
                    D8=["informal"], D9=["mobile-footer"], anc="P06"),
        "P15": dict(D1=["S2"], D2=["base64"], D3=["utf-8"], D5=["unmarked-quote(verbatim)", "top-posted"],
                    D6=["outlook-header-block", "outlook-word-html"], D8=["formal"], D9=["disclaimer-own-language"],
                    anc="P01"),
    }  # fmt: skip


M_COMMON: list[tuple[str, dict[str, Any]]] = [
    ("M01 bottom-posted reply", dict(D5=["bottom-posted"], D6=["thunderbird"], D1=["S1"], D2=["8bit"], carrier=True, reply=True)),
    ("M02 fresh text that looks like a marker", dict(D5=["fresh-text-looks-like-marker", "new"], D1=["S1"], D2=["8bit"], carrier=True)),
    ("M03 chain of 6+ hops, client change each hop, foreign gateway disclaimer",
     dict(D5=["chain-6+", "mixed-language"], D9=["disclaimer-foreign-language"], mixed=True, reply=True,
          D6=["gmail", "outlook-header-block", "outlook-separator", "apple", "thunderbird"], D1=["S1"], D2=["8bit"])),
    ("M04 forward of a forward of a reply (Outlook underscore rule)",
     dict(D5=["forward-of-forward", "inline-forward"], D6=["outlook-underscore"], D1=["S1"], D2=["quoted-printable"], carrier=True, forward=True)),
    ("M05 foreign-language disclaimer", dict(D9=["disclaimer-foreign-language"], D5=["mixed-language", "new"], D1=["S1"], D2=["8bit"], mixed=True)),
    ("M06 double-encoded UTF-8 inside a forwarded chain", dict(D3=["double-utf8"], D5=["inline-forward"], D1=["S1"], D2=["8bit"], forward=True)),
    ("M07 mislabelled superset charset", dict(D3=["mislabel-superset"], D1=["S1"], D2=["8bit"])),
    ("M08 undeclared 8-bit charset", dict(D3=["undeclared-8bit"], D1=["S1"], D2=["8bit"])),
    ("M09 HTML with meta-only charset", dict(D3=["meta-only-charset"], D1=["S3"], D2=["8bit"])),
    ("M10 two charsets in one message", dict(D3=["mixed-charsets-in-message"], D1=["S2"], D2=["quoted-printable", "base64"])),
    ("M11 empty or image-only HTML alternative", dict(D1=["S13", "S2"], D2=["base64"])),
    ("M12 unnamed pdf and unnamed rfc822 parts", dict(D4=["unnamed-part", "pdf"], D1=["S5", "S7"], D5=["attached-forward"], D2=["base64"], forward=True)),
    ("M13 rfc822-only forward, no covering text", dict(D1=["S7"], D5=["attached-forward"], D2=["base64"], forward=True)),
    ("M14 bounce (multipart/report)", dict(D1=["S11"], D2=["7bit", "8bit"])),
    ("M15 digest (multipart/digest)", dict(D1=["S12"], D2=["8bit"], carrier=True)),
    ("M16 gif + heic + tif + rtf + odt + xls children (xls: netns-confined, LibreOffice at identify)",
     dict(D4=["gif-signature", "heic", "tif", "rtf", "odt", "xls-legacy-office"], D1=["S5"], D2=["base64"], netns=True)),
    ("M17 duplicate copy (same Message-ID, other Received)", dict(D5=["duplicate-copy", "new"], D1=["S1"], D2=["8bit"], files=2)),
    ("M18 S/MIME detached + PGP/MIME signed", dict(D1=["S9"], D4=["p7s"], D2=["base64"], files=2)),
    ("M19 Apple HTML blockquote type=cite reply", dict(D6=["apple"], D1=["S2"], D5=["top-posted"], D2=["quoted-printable"], reply=True)),
    ("M20 Gmail HTML interleaved reply", dict(D6=["gmail"], D5=["interleaved"], D1=["S2"], D2=["base64"], reply=True)),
    ("M21 emoji-only short reply", dict(D5=["short-reply"], D1=["S1"], D2=["8bit"], reply=True)),
    ("M22 long or hostile attachment filename", dict(D4=["long-or-hostile-name", "txt"], D1=["S5"], D2=["base64"])),
    ("M23 csv + ics + zip + winmail.dat children", dict(D4=["csv", "ics", "zip", "winmail.dat"], D1=["S5"], D2=["base64"])),
    ("M24 format=flowed DelSp=yes reply", dict(D2=["flowed-delsp-yes"], D6=["thunderbird"], D5=["top-posted"], D1=["S1"], carrier=True, reply=True)),
    ("M25 format=flowed DelSp=no interleaved reply (v1 shape)",
     dict(D2=["flowed-delsp-no"], D6=["thunderbird"], D5=["interleaved"], D1=["S1"], carrier=True, reply=True)),
    ("M26 Outlook '-----Original Message-----' separator reply",
     dict(D6=["outlook-separator"], D5=["top-posted"], D1=["S1"], D2=["8bit"], carrier=True, reply=True)),
    ("M27 Apple Mail text-attachment-text (inline photo between two text parts, EML-D2)",
     dict(D1=["S14", "S5"], D4=["jpg-photo"], D2=["quoted-printable", "base64"])),
]  # fmt: skip
M_EXTRA_FIXED: dict[str, list[tuple[str, dict[str, Any]]]] = {
    "en": [("ME outlook for iOS footer + underscore rule reply", dict(D6=["outlook-ios-underscore", "outlook-underscore"], reply=True))],
    "ru": [(f"ME {c} reply", dict(D6=[c], reply=True)) for c in ["gmail-ru", "yandex", "mailru"]]
    + [("ME outlook-ru-otpravleno reply, text/plain and HTML (MINOR-2)", dict(D6=["outlook-ru-otpravleno"], reply=True, files=2))],
    "zh": [(f"ME {c} reply", dict(D6=[c], reply=True)) for c in ["qq-foxmail", "163"]],
    "es": [],
    "fa": [("ME short bidi reply", dict(D5=["short-reply"], reply=True))],
    "other": [("ME short bidi reply (ar)", dict(D5=["short-reply"], reply=True, lang="ar"))],
}  # fmt: skip

#: rule S3 of the format build specification, by tags (2.2): 0 named parts and no message/rfc822 part.
ATTACHMENT_FREE = [r for r, t in p_rows("en").items() if not t.get("D4") and "S7" not in t["D1"]]
#: the children each attachment-bearing P row carries (2.2: 8 a group).
P_CHILDREN = {"P05": 1, "P06": 2, "P10": 1, "P11": 1, "P13": 3}

#: THE CORPUS-SELECTION ROWS (DESIGN Rev 6 2.2 and 6, as amended by the owner after step 1). Promotion itself is the
#: candidate manifest's act at M1.7 (R-142-46 clause 4); nothing here writes a manifest row.
#: - R-142-72 (Q35, answer C): emails with attachments may enter, so all fifteen P rows of a group are promotable; each
#:   attachment counts as a document of its group but is reported BESIDE the synthetic allowance (the 15 emails use
#:   15 of it). It applies to real acquired emails too.
#: - R-142-88 (D-FMT, answer C): the synthesized emails enter for English and Russian, so no group is held.
#: - Precondition (R-142-72): the corpus tool counts attachments by parse_eml's walk before promotion (EML-A2; lane
#:   rb-manifest builds it).
SELECTION: dict[str, Any] = {
    "rows": list(p_rows("en")),
    "groups": list(GROUPS),
    "held_groups": [],
    "q35_answer": "C",
    "rulings": ["R-142-72", "R-142-88"],
    "precondition": "EML-A2: the corpus tool counts each attachment child by parse_eml's walk before promotion "
    "(R-142-72; lane rb-manifest)",
}


def row_language(group: str, row: str) -> str:
    if group != "other":
        return group
    for lang, rows in OTHER_SPLIT.items():
        if row in rows:
            return lang
    raise KeyError(row)


#: m-3 (REVIEW-r1): the defect ids of DESIGN Rev 6 1.8 that a P row can carry, as (id, the criterion that reads it,
#: the P rows its "Where" names, the languages it is limited to or None, the languages it excludes). A FAIL cell of
#: the scorer carries every id that names its row and criterion; a FAIL no id names is "unattributed" (a new defect
#: for the controller, 5.1). This labels a FAIL; it never writes an expected result (5.4).
DEFECTS_WHERE: list[tuple[str, str, list[str], frozenset[str] | None, frozenset[str]]] = [
    ("EML-F1", "F4", ["P02"], None, frozenset()),
    ("EML-Q4", "F4", ["P08", "P15"], None, frozenset()),
    ("EML-Q1", "F5", ["P08"], frozenset({"en"}), frozenset()),
    ("EML-Q2", "F5", ["P07", "P08", "P09", "P14", "P15"], None, frozenset({"en", "ru"})),
    ("EML-Q4", "F5", ["P08", "P15"], None, frozenset()),
    ("EML-Q8", "F5", ["P08"], frozenset({"ru"}), frozenset()),
    ("EML-Q9", "F5", ["P07"], None, frozenset()),
    ("EML-D1", "F7", ["P10"], None, frozenset()),
]
