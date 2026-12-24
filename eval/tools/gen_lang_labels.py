#!/usr/bin/env python3
"""GENERATE `src/km/common/lang_labels.py` from `models/lid.176.bin` (E8 Task 1b, spec §A1-R3).

Why this is generated and not hand-written (Fable review M5): a hand-written draft of the
176-row table was **175** rows, missed eight labels the model emits, carried seven the model
never emits and mis-placed ~15. A *count* test cannot catch a MIS-PLACED label, and a
mis-placed label is exactly what the credibility rule keys on — a Cyrillic language filed
under LATIN is *credible on Latin text*, which fails **OPEN**.

Two sources, one hard failure mode:

1. **The label SET comes from the model** (``get_labels()``), so it can never drift from what
   lid.176 actually emits.
2. **The SCRIPT comes from the model's own vocabulary where the evidence is strong.** lid.176's
   input vocabulary is 40,010 words: predict a label for each word, bucket the words by
   predicted label, and take each label's dominant Unicode script (``unicodedata.name``).
   Accept it automatically when the label has >= ``MIN_VOCAB_WORDS`` words and >=
   ``MIN_AGREEMENT`` of their letters agree. Measured 2026-09-02: 67 labels resolve this way —
   ``de`` 3,455 words / 1.00 Latin, ``ru`` 3,104 / 0.97 Cyrillic, ``he`` 775 / 0.99 Hebrew,
   ``ko`` 170 / 0.85 Hangul, ``fa`` 339 / 0.91 Arabic.
3. **Everything else comes from the explicit ``AMBIGUOUS`` table below**, one row per label with
   its script(s) and a one-line reason: the low-vocabulary labels (``krc``, ``tyv``, ``xal``,
   ``mrj``, ``bxr``, ``rue`` … one or two words each, where the census is noise), the bi-script
   languages, and the CJK labels the word census gets WRONG because the vocabulary is
   whitespace-tokenised (measured: ``ja`` reads 0.67 *Latin* and ``zh`` 0.57 *Latin*, both
   nonsense — which is why the automatic route is gated on a confidence bar, not trusted blindly).
4. **Fail loud, never guess quietly.** Exits non-zero if (a) any emitted label is resolved by
   neither route, or (b) an explicit row contradicts strong automatic evidence (the automatic
   script is not among the explicit ones). ``Script.OTHER`` is the only permitted "when in doubt"
   destination, and it is fail-SAFE: ``SCRIPT_READY[OTHER]`` is False, so the language reads
   ``UNSUPPORTED``.

Usage::

    PYTHONPATH="$PWD/src" python eval/tools/gen_lang_labels.py --check   # exit 1 on any drift
    PYTHONPATH="$PWD/src" python eval/tools/gen_lang_labels.py --write   # rewrite the module
"""

from __future__ import annotations

import argparse
import collections
import sys
import unicodedata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MODEL_PATH = REPO_ROOT / "models" / "lid.176.bin"
OUT_PATH = REPO_ROOT / "src" / "km" / "common" / "lang_labels.py"

#: A label needs this many vocabulary words before its census counts as evidence at all.
MIN_VOCAB_WORDS = 20
#: ... and this share of their letters must agree on one Unicode script.
MIN_AGREEMENT = 0.80

#: Unicode script (the first token of ``unicodedata.name``) -> the ``km.common.lang.Script``
#: member it belongs to. Everything absent here is ``Script.OTHER`` — the fail-safe bucket.
FINE_TO_SCRIPT: dict[str, str] = {
    "LATIN": "LATIN",
    "CYRILLIC": "CYRILLIC",
    "CJK": "HAN",
    "ARABIC": "ARABIC",
}

#: label -> (scripts, why it is not resolved from the model's own vocabulary census).
#: Everything here is a deliberate human judgement; everything NOT here is the model's.
# fmt: off
AMBIGUOUS: dict[str, tuple[tuple[str, ...], str]] = {
    "als": (("LATIN",), "Alemannic German; census too thin to auto-resolve"),
    "an": (("LATIN",), "Aragonese; census too thin to auto-resolve"),
    "ast": (("LATIN",), "Asturian; census too thin to auto-resolve"),
    "bar": (("LATIN",), "Bavarian; census too thin to auto-resolve"),
    "bcl": (("LATIN",), "Central Bikol; census too thin to auto-resolve"),
    "cbk": (("LATIN",), "Chavacano; census too thin to auto-resolve"),
    "co": (("LATIN",), "Corsican; census too thin to auto-resolve"),
    "cy": (("LATIN",), "Welsh; census too thin to auto-resolve"),
    "diq": (("LATIN",), "Zazaki; census too thin to auto-resolve"),
    "dsb": (("LATIN",), "Lower Sorbian; census too thin to auto-resolve"),
    "eml": (("LATIN",), "Emilian-Romagnol; census too thin to auto-resolve"),
    "frr": (("LATIN",), "North Frisian; census too thin to auto-resolve"),
    "fy": (("LATIN",), "West Frisian; census too thin to auto-resolve"),
    "ga": (("LATIN",), "Irish; census too thin to auto-resolve"),
    "gd": (("LATIN",), "Scottish Gaelic; census too thin to auto-resolve"),
    "gn": (("LATIN",), "Guarani; census too thin to auto-resolve"),
    "gv": (("LATIN",), "Manx; census too thin to auto-resolve"),
    "hif": (("LATIN",), "Fiji Hindi; census too thin to auto-resolve"),
    "hsb": (("LATIN",), "Upper Sorbian; census too thin to auto-resolve"),
    "ht": (("LATIN",), "Haitian Creole; census too thin to auto-resolve"),
    "ie": (("LATIN",), "Interlingue; census too thin to auto-resolve"),
    "ilo": (("LATIN",), "Ilocano; census too thin to auto-resolve"),
    "io": (("LATIN",), "Ido; census too thin to auto-resolve"),
    "jbo": (("LATIN",), "Lojban; census too thin to auto-resolve"),
    "jv": (("LATIN",), "Javanese; census too thin to auto-resolve"),
    "kw": (("LATIN",), "Cornish; census too thin to auto-resolve"),
    "lb": (("LATIN",), "Luxembourgish; census too thin to auto-resolve"),
    "li": (("LATIN",), "Limburgish; census too thin to auto-resolve"),
    "lmo": (("LATIN",), "Lombard; census too thin to auto-resolve"),
    "mg": (("LATIN",), "Malagasy; census too thin to auto-resolve"),
    "min": (("LATIN",), "Minangkabau; census too thin to auto-resolve"),
    "mt": (("LATIN",), "Maltese; census too thin to auto-resolve"),
    "mwl": (("LATIN",), "Mirandese; census too thin to auto-resolve"),
    "nah": (("LATIN",), "Nahuatl; census too thin to auto-resolve"),
    "nap": (("LATIN",), "Neapolitan; census too thin to auto-resolve"),
    "nn": (("LATIN",), "Norwegian Nynorsk; census too thin to auto-resolve"),
    "pam": (("LATIN",), "Kapampangan; census too thin to auto-resolve"),
    "pfl": (("LATIN",), "Palatine German; census too thin to auto-resolve"),
    "pms": (("LATIN",), "Piedmontese; census too thin to auto-resolve"),
    "qu": (("LATIN",), "Quechua; census too thin to auto-resolve"),
    "rm": (("LATIN",), "Romansh; census too thin to auto-resolve"),
    "sc": (("LATIN",), "Sardinian; census too thin to auto-resolve"),
    "scn": (("LATIN",), "Sicilian; census too thin to auto-resolve"),
    "sco": (("LATIN",), "Scots; census too thin to auto-resolve"),
    "so": (("LATIN",), "Somali; census too thin to auto-resolve"),
    "su": (("LATIN",), "Sundanese; census too thin to auto-resolve"),
    "sw": (("LATIN",), "Swahili; census too thin to auto-resolve"),
    "tk": (("LATIN",), "Turkmen; census too thin to auto-resolve"),
    "vec": (("LATIN",), "Venetian; census too thin to auto-resolve"),
    "vep": (("LATIN",), "Veps; census too thin to auto-resolve"),
    "vls": (("LATIN",), "West Flemish; census too thin to auto-resolve"),
    "wa": (("LATIN",), "Walloon; census too thin to auto-resolve"),
    "yo": (("LATIN",), "Yoruba; census too thin to auto-resolve"),
    "av": (("CYRILLIC",), "Avar; census too thin to auto-resolve"),
    "ba": (("CYRILLIC",), "Bashkir; census too thin to auto-resolve"),
    "bxr": (("CYRILLIC",), "Russia Buriat; census too thin to auto-resolve"),
    "ce": (("CYRILLIC",), "Chechen; census too thin to auto-resolve"),
    "cv": (("CYRILLIC",), "Chuvash; census too thin to auto-resolve"),
    "krc": (("CYRILLIC",), "Karachay-Balkar; census too thin to auto-resolve"),
    "kv": (("CYRILLIC",), "Komi; census too thin to auto-resolve"),
    "lez": (("CYRILLIC",), "Lezghian; census too thin to auto-resolve"),
    "mhr": (("CYRILLIC",), "Meadow Mari; census too thin to auto-resolve"),
    "mrj": (("CYRILLIC",), "Hill Mari; census too thin to auto-resolve"),
    "myv": (("CYRILLIC",), "Erzya; census too thin to auto-resolve"),
    "os": (("CYRILLIC",), "Ossetian; census too thin to auto-resolve"),
    "rue": (("CYRILLIC",), "Rusyn; census too thin to auto-resolve"),
    "sah": (("CYRILLIC",), "Yakut; census too thin to auto-resolve"),
    "tg": (("CYRILLIC",), "Tajik; census too thin to auto-resolve"),
    "tyv": (("CYRILLIC",), "Tuvan; census too thin to auto-resolve"),
    "xal": (("CYRILLIC",), "Kalmyk; census too thin to auto-resolve"),
    "kk": (("CYRILLIC", "LATIN"), "Kazakh; live use in BOTH orthographies"),
    "mn": (("CYRILLIC", "LATIN"), "Mongolian; live use in BOTH orthographies"),
    "sh": (("CYRILLIC", "LATIN"), "Serbo-Croatian; live use in BOTH orthographies"),
    "sr": (("CYRILLIC", "LATIN"), "Serbian; live use in BOTH orthographies"),
    "uz": (("CYRILLIC", "LATIN"), "Uzbek; live use in BOTH orthographies"),
    "ku": (("LATIN", "ARABIC"), "Kurdish; Kurmanji Latin + Sorani (label ckb) Arabic"),
    "wuu": (("HAN",), "Wu Chinese; the word census reads Latin — spaceless script"),
    "yue": (("HAN",), "Cantonese; the word census reads Latin — spaceless script"),
    "zh": (("HAN",), "Chinese; the word census reads Latin — spaceless script"),
    "ja": (("HAN", "OTHER"), "Japanese; kanji Han + kana (no Script member)"),
    "arz": (("ARABIC",), "Egyptian Arabic; census too thin to auto-resolve"),
    "azb": (("ARABIC",), "South Azerbaijani; census too thin to auto-resolve"),
    "ckb": (("ARABIC",), "Central Kurdish (Sorani); census too thin to auto-resolve"),
    "lrc": (("ARABIC",), "Northern Luri; census too thin to auto-resolve"),
    "mzn": (("ARABIC",), "Mazanderani; census too thin to auto-resolve"),
    "pnb": (("ARABIC",), "Western Punjabi (Shahmukhi); census too thin to auto-resolve"),
    "ps": (("ARABIC",), "Pashto; census too thin to auto-resolve"),
    "sd": (("ARABIC",), "Sindhi; census too thin to auto-resolve"),
    "ug": (("ARABIC",), "Uyghur; census too thin to auto-resolve"),
    "ur": (("ARABIC",), "Urdu; census too thin to auto-resolve"),
    "am": (("OTHER",), "Amharic; Ethiopic script — no Script member"),
    "as": (("OTHER",), "Assamese; Bengali script — no Script member"),
    "bh": (("OTHER",), "Bhojpuri; Devanagari script — no Script member"),
    "bn": (("OTHER",), "Bengali; Bengali script — no Script member"),
    "bpy": (("OTHER",), "Bishnupriya; Bengali script — no Script member"),
    "dty": (("OTHER",), "Doteli; Devanagari script — no Script member"),
    "dv": (("OTHER",), "Dhivehi; Thaana script — no Script member"),
    "gom": (("OTHER",), "Goan Konkani; Devanagari script — no Script member"),
    "km": (("OTHER",), "Khmer; Khmer script — no Script member"),
    "kn": (("OTHER",), "Kannada; Kannada script — no Script member"),
    "lo": (("OTHER",), "Lao; Lao script — no Script member"),
    "mai": (("OTHER",), "Maithili; Devanagari script — no Script member"),
    "ml": (("OTHER",), "Malayalam; Malayalam script — no Script member"),
    "my": (("OTHER",), "Burmese; Myanmar script — no Script member"),
    "ne": (("OTHER",), "Nepali; Devanagari script — no Script member"),
    "new": (("OTHER",), "Newari; Devanagari script — no Script member"),
    "or": (("OTHER",), "Odia; Odia script — no Script member"),
    "pa": (("OTHER",), "Punjabi; Gurmukhi script — no Script member"),
    "sa": (("OTHER",), "Sanskrit; Devanagari script — no Script member"),
    "si": (("OTHER",), "Sinhala; Sinhala script — no Script member"),
    "th": (("OTHER",), "Thai; Thai script — no Script member"),
    "xmf": (("OTHER",), "Mingrelian; Georgian script — no Script member"),
}
# fmt: on

#: script-set -> the constant it is emitted as, in emission order. A resolved label whose script
#: set matches no group is a hard failure: adding a group is a deliberate act.
GROUPS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        "LATIN_LABELS",
        ("LATIN",),
        "#: Latin-script labels. ({n})",
    ),
    (
        "CYRILLIC_LABELS",
        ("CYRILLIC",),
        "#: Cyrillic-script labels. ({n})",
    ),
    (
        "BISCRIPT_CYRILLIC_LATIN_LABELS",
        ("CYRILLIC", "LATIN"),
        "#: Labels in live use in BOTH Cyrillic and Latin orthographies. ({n})",
    ),
    (
        "BISCRIPT_LATIN_ARABIC_LABELS",
        ("ARABIC", "LATIN"),
        "#: Kurdish is written in Latin (Kurmanji) and Arabic (Sorani is the separate label"
        " `ckb`). ({n})",
    ),
    (
        "HAN_LABELS",
        ("HAN",),
        "#: Han-script labels (Chinese and its written variants). ({n})",
    ),
    (
        "HAN_PLUS_OTHER_LABELS",
        ("HAN", "OTHER"),
        "#: Japanese: Han (kanji) plus kana, which SCRIPT_RANGES does not enumerate ->"
        " Script.OTHER. ({n})",
    ),
    (
        "ARABIC_LABELS",
        ("ARABIC",),
        "#: Arabic-script labels. ({n})",
    ),
    (
        "OTHER_SCRIPT_LABELS",
        ("OTHER",),
        """#: Everything else lid.176 emits: Greek, Hangul, Thai, Hebrew, Devanagari, Ethiopic,
#: Georgian, Armenian, the Indic and South-East Asian scripts, Tibetan, Thaana ... None of these
#: has a `Script` member, so they all land in `Script.OTHER`. ({n})
#:
#: KNOWN RESIDUAL (spec §A1-R3, measured): OTHER is ONE bucket, so a Greek sigma inside an
#: English line makes a confident `ko` label technically credible. Corpus incidence of the whole
#: en/Greek class is 15 paragraphs of 39,388 voting labels and none carried a ko/th label. The
#: fix is finer `Script` members, which is the same code change that promotes those scripts.""",
    ),
)

HEADER = '''"""lid.176's 176 language labels, grouped by the script(s) they are written in.

GENERATED by `eval/tools/gen_lang_labels.py` from `models/lid.176.bin` — do NOT hand-edit; re-run
the generator and commit what it writes. DATA, not logic: `km.common.lang.FASTTEXT_SCRIPTS` is
built from these groups. Kept in its own module so the 176-row table diffs cleanly and `lang.py`
stays readable.

A label's group answers exactly one question (spec §A2.1 rule R4): "if lid.176 confidently says
this paragraph is <code>, which scripts must APPEAR in the paragraph for that to be credible?"
Not "which script is it usually written in" — `sr`, `kk` and `mn` are in live use in both
Cyrillic and Latin, so both count as credible for them.
"""

from __future__ import annotations
'''

FOOTER_COMMENT = (
    "#: Every label lid.176 can emit — the completeness pin (Task 1b test). 176 exactly."
)


def _fine_script(ch: str) -> str | None:
    try:
        name = unicodedata.name(ch)
    except ValueError:
        return None
    return name.split()[0]


def census(model) -> dict[str, tuple[str | None, float, int]]:
    """label -> (dominant km Script name, agreement share, vocabulary words).

    ``model`` is a ``fasttext.FastText._FastText``; the package ships no type information, so
    the parameter is deliberately unannotated rather than carrying a ``# type: ignore``.
    """
    words = list(model.get_words())
    predicted, _ = model.predict(words, k=1)
    buckets: dict[str, list[str]] = collections.defaultdict(list)
    for word, labels in zip(words, predicted, strict=True):
        buckets[labels[0].removeprefix("__label__")].append(word)

    out: dict[str, tuple[str | None, float, int]] = {}
    for label, bucket in buckets.items():
        counts: collections.Counter[str] = collections.Counter()
        for word in bucket:
            for ch in word:
                if ch.isalpha():
                    fine = _fine_script(ch)
                    if fine is not None:
                        counts[fine] += 1
        total = sum(counts.values())
        if not total:
            out[label] = (None, 0.0, len(bucket))
            continue
        fine, hits = counts.most_common(1)[0]
        out[label] = (FINE_TO_SCRIPT.get(fine, "OTHER"), hits / total, len(bucket))
    return out


def resolve(emitted: list[str], counted: dict[str, tuple[str | None, float, int]]):
    """label -> its script set, plus the list of hard failures."""
    resolved: dict[str, tuple[str, ...]] = {}
    failures: list[str] = []
    for label in sorted(emitted):
        script, share, words = counted.get(label, (None, 0.0, 0))
        strong = script is not None and words >= MIN_VOCAB_WORDS and share >= MIN_AGREEMENT
        explicit = AMBIGUOUS.get(label)
        if explicit is not None:
            scripts = tuple(sorted(explicit[0]))
            if strong and script not in scripts:
                failures.append(
                    f"{label}: the explicit row says {scripts} but the model's own vocabulary "
                    f"reads {script} on {words} words at {share:.2f} agreement"
                )
            resolved[label] = scripts
        elif strong:
            assert script is not None
            resolved[label] = (script,)
        else:
            failures.append(
                f"{label}: resolved by NEITHER route — {words} vocabulary words, dominant "
                f"{script} at {share:.2f}; add an AMBIGUOUS row naming its script"
            )
    for label in sorted(set(AMBIGUOUS) - set(emitted)):
        failures.append(f"{label}: AMBIGUOUS row for a label the model never emits")
    return resolved, failures


def _wrap(name: str, labels: tuple[str, ...]) -> str:
    items = [f'"{label}"' for label in labels]
    head = f"{name}: tuple[str, ...] = ("
    single = head + ", ".join(items) + ("," if len(items) == 1 else "") + ")"
    if len(single) <= 100:
        return single
    lines: list[str] = [head]
    current = "   "
    for item in items:
        candidate = f"{current} {item},"
        if len(candidate) > 99:
            lines.append(current)
            current = f"    {item},"
        else:
            current = candidate
    lines.append(current)
    lines.append(")")
    return "\n".join(lines)


def render(resolved: dict[str, tuple[str, ...]]) -> str:
    grouped: dict[tuple[str, ...], list[str]] = collections.defaultdict(list)
    for label, scripts in resolved.items():
        grouped[scripts].append(label)
    known = {tuple(sorted(scripts)) for _, scripts, _ in GROUPS}
    unknown = sorted(set(grouped) - known)
    if unknown:
        raise SystemExit(
            f"script sets with no emission group: {unknown} — adding a group is a deliberate act"
        )

    parts: list[str] = [HEADER, "# fmt: off\n"]
    for name, scripts, comment in GROUPS:
        labels = tuple(sorted(grouped.get(tuple(sorted(scripts)), ())))
        parts.append(comment.format(n=len(labels)))
        parts.append(_wrap(name, labels))
        parts.append("")
    parts.append("# fmt: on\n")
    parts.append(FOOTER_COMMENT)
    parts.append("LID176_LABELS: tuple[str, ...] = (")
    for i, (name, _, _) in enumerate(GROUPS):
        parts.append(f"    {name}" if i == 0 else f"    + {name}")
    parts.append(")")
    return "\n".join(parts).rstrip("\n") + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="exit 1 if the module is out of date")
    mode.add_argument("--write", action="store_true", help="rewrite the module")
    args = parser.parse_args(argv)

    import fasttext

    model = fasttext.load_model(str(MODEL_PATH))
    emitted = [label.removeprefix("__label__") for label in model.get_labels()]
    counted = census(model)
    resolved, failures = resolve(emitted, counted)
    if failures:
        print("gen_lang_labels: FAILED\n  " + "\n  ".join(failures), file=sys.stderr)
        return 1

    rendered = render(resolved)
    if args.write:
        OUT_PATH.write_text(rendered, encoding="utf-8")
        print(f"wrote {OUT_PATH} ({len(resolved)} labels)")
        return 0

    current = OUT_PATH.read_text(encoding="utf-8") if OUT_PATH.exists() else ""
    if current != rendered:
        print(
            f"gen_lang_labels: {OUT_PATH} is out of date — re-run with --write and commit it",
            file=sys.stderr,
        )
        return 1
    print(f"gen_lang_labels: {OUT_PATH} is current ({len(resolved)} labels)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
