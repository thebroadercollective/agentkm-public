"""Cyrillic → Latin romanization: GOST 7.79-2000 System B + BGN/PCGN, both ALIASES for finding.

A THING'S NAME STANDS AS THE DOCUMENTS WRITE IT, in every script (owner R-147-355, OI-1395, which amends FR-K1 for Cyrillic as
O-3 (i) did for Han; Persian and Arabic names alike). Every mint stores the cleaned surface; no romanisation of this module is
ever a name. A store filled before that holds Cyrillic names in GOST form until it is reset: every reader takes both
(:func:`name_forms`, :func:`romanised_name`).

Two DIFFERENT jobs need two DIFFERENT schemes (OI-71):

  * **GOST 7.79-2000 System B** (`gost_779b`) is what `entity_aliases.alias_translit` stores and the alphabet the code rules
    compare a Cyrillic name with a Latin one in. GOST-B is a *lossless round-trip* scheme (х→x, ц→c/cz, soft letters
    carry a trailing grave `` ` ``).
  * **BGN/PCGN convention** (`bgn_pcgn`) is a PROBE/INDEX-SIDE scheme only. English sources write
    *Kherson*, not GOST's *Xerson* (Херсон); *Enigma*, not *E`nigma* (Энигма). GOST's lossless
    output therefore never trigram-matches the English surface, so a *second*, convention-following
    romanization is what a blocking probe needs. BGN output is stored in `entity_aliases.alias_translit_en`
    and used by `translit_variants()` to build the cross-script blocking probe set.

GOST System B is diacritic-free: it encodes the letters that need marks in the other systems with
digraphs (ж→zh, щ→shh) and a trailing grave accent (`` ` ``) for the soft letters (ъ→``, ь→`,
ы→y`, э→e`).

Properties (asserted in tests):
  * lossless on the pinned fixtures — ГОСТ→GOST, Задвижка→Zadvizhka, Щёлково→Shhyolkovo;
  * idempotent on Latin input (Latin letters and back-ticks pass through unchanged), so
    `gost_779b(gost_779b(x)) == gost_779b(x)`;
  * the ц-context rule: ц→c when the following letter romanizes starting with e/i/y/j
    (the Cyrillic set е/ё/и/й/ы/э/ю/я — GOST System B keys on the output Latin letter),
    cz otherwise;
  * capitalization preserved — an uppercase Cyrillic letter title-cases its romanization
    (``Ж``→``Zh``, ``Ё``→``Yo``), a single-char romanization simply upper-cases (``Г``→``G``).
"""

from __future__ import annotations

import re as _re
from functools import lru_cache as _lru_cache

# Lowercase Cyrillic → System B Latin. ц is handled separately (context-sensitive).
_MAP: dict[str, str] = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "yo",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "j",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "x",
    "ч": "ch",
    "ш": "sh",
    "щ": "shh",
    "ъ": "``",
    "ы": "y`",
    "ь": "`",
    "э": "e`",
    "ю": "yu",
    "я": "ya",
}

# ц → c before these letters (their romanizations start with e/i/y/j), cz otherwise.
# GOST 7.79-2000 System B keys the ц rule on the FOLLOWING Latin letter (e/i/y/j), so the
# trigger set is every Cyrillic letter whose System-B romanization begins with one of them:
# е→e, ё→yo, и→i, й→j, ы→y`, э→e`, ю→yu, я→ya (e.g. Цюрих→Cyurix, not Czyurix).
_C_FRONT = set("еёиыэюйяЕЁИЫЭЮЙЯ")


def _titlecase(roman: str) -> str:
    """Title-case a romanization of an uppercase Cyrillic letter (first char up, rest down)."""
    if len(roman) == 1:
        return roman.upper()
    return roman[0].upper() + roman[1:]


def gost_779b(text: str) -> str:
    """Romanize Cyrillic text per GOST 7.79-2000 System B. Non-Cyrillic passes through."""
    out: list[str] = []
    for i, ch in enumerate(text):
        low = ch.lower()
        if low == "ц":
            nxt = text[i + 1] if i + 1 < len(text) else ""
            roman = "c" if nxt in _C_FRONT else "cz"
        elif low in _MAP:
            roman = _MAP[low]
        else:
            out.append(ch)
            continue
        out.append(_titlecase(roman) if ch.isupper() else roman)
    return "".join(out)


_RU_ALPHABET = set("абвгдеёжзийклмнопрстуфхцчшщъыьэюяАБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ")


def has_cyrillic(s: str) -> bool:
    """True if any letter is Cyrillic: the Russian alphabet or one of the other letters the two tables know, so a name
    with no Russian letter at all ('Її', 'Њ') is one too (single shared definition of the alias writers, T8-DA-4)."""
    return any(ch in _RU_ALPHABET or ch.lower() in _BGN_MAP for ch in s)


def romanised_name(name: str) -> str:
    """The form code COMPARES a thing's stored name in when the other side may be Latin: the GOST romanisation of a
    Cyrillic name (what ``alias_translit`` stores of it), any other name as it stands. Never shown and never stored as a
    name (OI-1395): a name stands as the documents write it."""
    return gost_779b(name) if has_cyrillic(name) else name


def name_forms(name: str) -> tuple[str, ...]:
    """A thing's stored name as the code rules read it among its forms: itself, and its romanisation where that is
    another string. A rule that stands down between two scripts (km.claims.decide: "a cross-script pair") sees a Russian
    name beside a Latin one only through the second."""
    return tuple(dict.fromkeys((name, romanised_name(name))))


# ---------------------------------------------------------------------------
# BGN/PCGN convention romanization — PROBE/INDEX side only (OI-71).
# ---------------------------------------------------------------------------

# Lowercase Cyrillic → BGN/PCGN-convention Latin. Multi-char keys checked first so digraph
# Ukrainian letters resolve before their base. This is the romanization English sources use
# (х→kh, ц→ts, ч→ch, ш→sh, щ→shch, ж→zh, й/ы→y). Soft/hard signs are dropped.
_BGN_MAP: dict[str, str] = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
    # Ukrainian letters (the corpus carries UA toponyms/names).
    "і": "i",
    "ї": "yi",
    "є": "ye",
    "ґ": "g",
    # Serbian, Macedonian and Belarusian letters: without them the stored form is half Cyrillic and finds nothing.
    "ј": "j",
    "љ": "lj",
    "њ": "nj",
    "ђ": "dj",
    "ћ": "c",
    "џ": "dz",
    "ѓ": "gj",
    "ќ": "kj",
    "ѕ": "dz",
    "ў": "w",
}


def bgn_pcgn(text: str) -> str:
    """Romanize Cyrillic text per the BGN/PCGN convention English sources use (probe-side only,
    OI-71). Non-Cyrillic passes through unchanged, so it is idempotent on Latin input. Uppercase
    Cyrillic title-cases its romanization (Ж→Zh, Х→Kh); soft/hard signs drop."""
    out: list[str] = []
    for ch in text:
        low = ch.lower()
        roman = _BGN_MAP.get(low)
        if roman is None:
            out.append(ch)
            continue
        out.append(_titlecase(roman) if ch.isupper() and roman else roman)
    return "".join(out)


def _exonyms_path():
    from pathlib import Path

    return Path(__file__).resolve().parent / "data" / "exonyms_ru_en.tsv"


def _parse_exonym_lines() -> list[tuple[str, str]]:
    """Parse the shipped exonym TSV into (cyrillic, latin) pairs. Blank lines and `#` comments
    are skipped. Every data line MUST be exactly two tab-separated bare-name fields (the shape is
    enforced by tests/unit/claims/test_translit_variants.py, the gold-contamination guard)."""
    pairs: list[tuple[str, str]] = []
    raw = _exonyms_path().read_text(encoding="utf-8")
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 2:
            raise ValueError(f"exonyms_ru_en.tsv: line is not a bare 2-column name pair: {line!r}")
        cyr, lat = parts[0].strip(), parts[1].strip()
        if not cyr or not lat:
            raise ValueError(f"exonyms_ru_en.tsv: empty field in line: {line!r}")
        pairs.append((cyr, lat))
    return pairs


@_lru_cache(maxsize=1)
def _load_exonyms() -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Return (forward, reverse) exonym maps. forward: casefold(cyrillic) → [latin, …];
    reverse: casefold(latin) → [cyrillic, …]. Multi-valued because a Cyrillic name can have
    several accepted English spellings (Киев → Kyiv, Kiev)."""
    forward: dict[str, list[str]] = {}
    reverse: dict[str, list[str]] = {}
    for cyr, lat in _parse_exonym_lines():
        forward.setdefault(cyr.casefold(), []).append(lat)
        reverse.setdefault(lat.casefold(), []).append(cyr)
    return forward, reverse


def _surname_ending_variants(name: str) -> set[str]:
    """Common RU/UA surname-ending spelling variants of a BGN romanization: …iy → …y / …i
    (Zelenskiy → Zelensky / Zelenski). Probe-side only; broadens blocking recall, never a
    canonical name."""
    out: set[str] = set()
    if name.endswith("iy"):
        out.add(name[:-2] + "y")
        out.add(name[:-2] + "i")
    return out


def translit_variants(surface: str) -> set[str]:
    """Blocking-probe set for a surface (OI-71). For a CYRILLIC surface: {gost_779b, bgn_pcgn}
    ∪ forward-exonym spellings ∪ common surname-ending variants of the BGN form. For a LATIN
    surface: {surface} ∪ reverse-exonym Cyrillic spellings. The set always contains the surface's
    own natural romanization(s); it is the input to the cross-script blocking arm."""
    forward, reverse = _load_exonyms()
    if has_cyrillic(surface):
        variants: set[str] = {gost_779b(surface), bgn_pcgn(surface)}
        variants.update(forward.get(surface.casefold(), []))
        for v in list(variants):
            variants.update(_surname_ending_variants(v))
        return variants
    variants = {surface}
    variants.update(reverse.get(surface.casefold(), []))
    return variants


# ---------------------------------------------------------------------------
# ENGLISH-convention forms — BRIDGE-ONLY probe side (session 113 lane L-BR row 1; owner finding F-113-1).
# ---------------------------------------------------------------------------

#: The rule set the bridge's "translit_en" arm probes (controller ruling D-BR-1, session 113, on lane L-BR's store census
#: eval/reports/session-113/lanes/br/probes/q05_rules_fanout_floor.json):
#:   R1  й -> i after a vowel, not before a vowel, never word-initial (Николай -> Nikolai, -ай/-ей/-ой -> ai/ei/oi);
#:   R2  per-WORD -ий / -ый ending -> -y / -i / (dropped) — composed with every other rule (Fable plan r1 fold 3:
#:       Чайковский -> Chaikovsky needs R1 AND the ending together); translit_variants applies its -iy rule only at the
#:       END OF THE WHOLE STRING, so a first name ("Dmitriy Medvedev") never got it;
#:   R5  -ия / -ья ending -> -ia (Мария -> Maria, Якутия -> Yakutia).
#: ACRONYM GUARD: an all-uppercase token gets no English rule (its BGN form only).
ENGLISH_RULES_PINNED: frozenset[str] = frozenset({"R1", "R2", "R5"})

_EN_VOWELS = set("аеёиоуыэюя")
_EN_TOKEN_SPLIT = _re.compile(r"(\s+|-)")


def _english_word_options(word: str) -> list[list[tuple[int, str]]]:
    """Per-position alternatives for ONE lower-case Cyrillic word, each option (cost, latin): cost 0 = the BGN form,
    1 = one English rule applied, 2 = the dropped-ending form (last resort)."""
    out: list[list[tuple[int, str]]] = []
    n = len(word)
    i = 0
    while i < n:
        ch = word[i]
        prev = word[i - 1] if i > 0 else ""
        nxt = word[i + 1] if i + 1 < n else ""
        if ch in "иы" and nxt == "й" and i + 2 == n:  # R2: the -ий / -ый ending of THIS word
            base = bgn_pcgn(ch) + bgn_pcgn("й")
            if ch == "и":
                out.append([(0, base), (1, "y"), (1, "i"), (2, "")])
            else:
                out.append([(0, base), (1, "y"), (2, "")])
            i += 2
            continue
        if ch in "иь" and nxt == "я" and i + 2 == n:  # R5: the -ия / -ья ending
            out.append([(0, bgn_pcgn(ch) + bgn_pcgn("я")), (1, "ia")])
            i += 2
            continue
        if ch == "й" and prev in _EN_VOWELS and (nxt == "" or nxt not in _EN_VOWELS):  # R1
            out.append([(0, bgn_pcgn(ch)), (1, "i")])
            i += 1
            continue
        out.append([(0, bgn_pcgn(ch))])
        i += 1
    return out


def _combine(
    parts: list[list[tuple[int, str]]], limit: int
) -> list[tuple[int, tuple[int, ...], str]]:
    """Cartesian product of per-position options ordered by (total cost, option indices) — the deterministic
    RULE-PRIORITY order (Fable plan r1 fold 8: never an alphabetical truncation), pruned to ``limit`` per step."""
    combos: list[tuple[int, tuple[int, ...], str]] = [(0, (), "")]
    for opts in parts:
        combos = [
            (c + oc, idx + (k,), f + o) for c, idx, f in combos for k, (oc, o) in enumerate(opts)
        ]
        combos.sort(key=lambda t: (t[0], t[1]))
        combos = combos[:limit]
    return combos


def english_variants(surface: str, *, cap: int = 64) -> list[str]:
    """ENGLISH-convention romanisations of a Cyrillic surface (rules ENGLISH_RULES_PINNED), per WORD, in deterministic
    priority order (fewest rule applications first; the all-BGN form first), at most ``cap``, deduplicated
    case-insensitively. BRIDGE-ONLY and probe-side: never a canonical name, and deliberately NOT part of
    :func:`translit_variants` (the resolver's blocking probe set and an adjudication feature read that one; changing it
    would re-key resolution). A non-Cyrillic surface yields []."""
    if not has_cyrillic(surface):
        return []
    limit = max(cap, 1) * 4
    parts: list[list[tuple[int, str]]] = []
    for tok in _EN_TOKEN_SPLIT.split(surface):
        low = tok.lower()
        plain = bool(tok) and all(c in _RU_ALPHABET for c in tok)
        if not plain or (
            len(tok) >= 2 and tok.isupper()
        ):  # non-Russian token, or the ACRONYM GUARD
            parts.append([(0, bgn_pcgn(tok))])
            continue
        forms: list[tuple[int, str]] = []
        seen_w: set[str] = set()
        for c, _idx, f in _combine(_english_word_options(low), limit):
            if f and f not in seen_w:
                seen_w.add(f)
                forms.append((c, f[:1].upper() + f[1:] if tok[:1].isupper() else f))
        parts.append(forms or [(0, bgn_pcgn(tok))])
    out: list[str] = []
    seen: set[str] = set()
    for _c, _idx, f in _combine(parts, limit):
        key = f.casefold()
        if f.strip() and key not in seen:
            seen.add(key)
            out.append(f)
        if len(out) >= cap:
            break
    return out


# ---------------------------------------------------------------------------
# Han → tone-less pinyin — PROBE/INDEX side only (B5, W8-4 step 5 precondition (a)).
# ---------------------------------------------------------------------------


def has_han(s: str) -> bool:
    """True if ANY character of ``s`` is Han, by ``km.common.lang``'s own script table.

    ANY, not DOMINANT, and deliberately so: the pinyin column is a RECALL surface, and a mostly
    Latin surface carrying one Han morpheme (``Sinopec 中石化``) is exactly the mention a pinyin
    probe should be able to bridge. The refusal that keeps this safe is the accept-band cap on
    the arm, not a narrow producer (see ``km.claims.blocking.PINYIN_VIA``).
    """
    from km.common.lang import Script, script_of

    return any(script_of(ch) is Script.HAN for ch in s)


def _lazy_pinyin():
    """Import ``pypinyin`` on first use. Module-level it costs ~0.2 s of start-up in every one of
    the 45 workers (measured: ``python -X importtime -c 'import pypinyin'`` → 234,891 µs
    cumulative), and only the zh path ever needs it."""
    from pypinyin import Style, lazy_pinyin

    return lazy_pinyin, Style


def han_pinyin(surface: str) -> str | None:
    """Tone-less, lowercase, space-joined pinyin of a Han surface — ``None`` when there is no Han.

    This is what ``km.entity_aliases.alias_translit_pinyin`` stores and what the ``pinyin``
    blocking arm probes. It is **never** a canonical name: a Han surface is minted
    VERBATIM (FR-K1 as amended by owner ruling O-3(i)), because pinyin is lossy on
    tone AND on homophones — ``史``/``使``/``始`` all read ``shi``. That lossiness is the whole
    reason the arm is capped below ``accept_band``: recall only, never an accept.

    The exact call is ``pypinyin.lazy_pinyin(surface, style=pypinyin.Style.NORMAL)``.
    ``Style.NORMAL`` is the tone-less style (``绿`` → ``lv``, not ``lǜ``); ``lazy_pinyin`` is
    pure-Python and offline — it reads a shipped table and makes no network call (NFR-1).

    Decided behaviour, all pinned by ``tests/unit/claims/test_pinyin_alias.py``:

    * **no Han at all → ``None``** (not the surface unchanged). A Latin or Cyrillic alias must
      leave the column NULL, so the arm's probe can never trigram-match a RU/EN alias against
      itself and manufacture a cross-script candidate out of same-script text.
    * **mixed Han/Latin → both are kept**: the Han runs romanize, every other character passes
      through where it stood (``Beijing 北京 Ltd`` → ``beijing bei jing ltd``). Dropping the
      Latin run would throw away the part of the surface most likely to match.
    * whitespace is collapsed to single spaces and the result is lowercased; an all-whitespace
      result is ``None``.
    """
    if not has_han(surface):
        return None
    lazy_pinyin, Style = _lazy_pinyin()
    joined = " ".join(lazy_pinyin(surface, style=Style.NORMAL))
    out = " ".join(joined.split()).lower()
    return out or None


# ---------------------------------------------------------------------------
# Persian (fa) romanisation — RECALL ONLY (Farsi FA-B4, DESIGN §2.5; session 141b, L-ENT)
# ---------------------------------------------------------------------------
#
# A deterministic, LOSSY, UN/BGN-PCGN-style simplified table. Short vowels are unwritten in
# Persian, so the generic rule guesses them (one vowel V per variant, V in a/e/o): after the
# first consonant of a word that is followed by another consonant (Persian has no word-initial
# cluster), and before the third consonant of any three-consonant run. ث/س/ص → s and ذ/ز/ض/ظ → z
# collide by design. A small table of very common names and places carries the conventional
# spellings (محمد → Mohammad / Muhammad / Mohamad / Mohammed) that no vowel rule reaches.
#
# It feeds ONLY ``km.entity_aliases.alias_translit_fa`` (migration 0070) and the ``translit_fa``
# blocking arm, whose hits are capped below ``accept_band`` (``CROSS_SCRIPT_VIAS``). It is never
# a canonical name: an Arabic-script surface mints VERBATIM (FR-K1 option (i), zh O-3(i)).

#: Consonant letters (after F0: Arabic yeh/kaf already folded to ی/ک) → Latin.
_FA_CONS: dict[str, str] = {
    "ب": "b",
    "پ": "p",
    "ت": "t",
    "ث": "s",
    "ج": "j",
    "چ": "ch",
    "ح": "h",
    "خ": "kh",
    "د": "d",
    "ذ": "z",
    "ر": "r",
    "ز": "z",
    "ژ": "zh",
    "س": "s",
    "ش": "sh",
    "ص": "s",
    "ض": "z",
    "ط": "t",
    "ظ": "z",
    "غ": "gh",
    "ف": "f",
    "ق": "gh",
    "ک": "k",
    "گ": "g",
    "ل": "l",
    "م": "m",
    "ن": "n",
    "ه": "h",
    "ة": "h",
}

#: Glottal letters (ع ayn; ء/ئ hamza carriers). Review r1 MEDIUM-2: they were simply DROPPED,
#: so an ayn-initial or ayn-medial name lost its vowel (عباس → 'bas', عمر → 'mar'). They now
#: open an unwritten-vowel SLOT ("V", "*") — mirroring the word-initial bare-alef rule — when
#: word-initial (unless an alef follows, which opens the slot itself), or when the previous unit
#: is a consonant and the next character is a consonant; elsewhere (after a vowel, medially
#: before ا/و/ی, word-final) they stay silent. ؤ keeps its و reading.
_FA_GLOTTAL = frozenset("عءئ")

#: Very common names/places (keyed by ``fa_key`` of the WORD) → conventional spellings, most
#: common first. Generic knowledge, NOT drawn from any gold pack (gold-contamination rule).
_FA_COMMON: dict[str, tuple[str, ...]] = {
    "محمد": ("mohammad", "muhammad", "mohamad", "mohammed"),
    "علی": ("ali",),
    "علیرضا": ("alireza", "ali reza"),
    "عباس": ("abbas", "abas"),
    "عبدالله": ("abdollah", "abdullah", "abdolah"),
    "سعید": ("saeed", "saeid", "said"),
    "عمر": ("omar", "umar"),
    "عراق": ("iraq", "eraq", "araq"),
    "حسین": ("hossein", "hussein", "hosein"),
    "حسن": ("hassan", "hasan"),
    "رضا": ("reza",),
    "احمد": ("ahmad", "ahmed"),
    "مهدی": ("mehdi", "mahdi"),
    "فاطمه": ("fatemeh", "fatima"),
    "زهرا": ("zahra",),
    "مریم": ("maryam",),
    "تهران": ("tehran",),
    "ایران": ("iran",),
    "اصفهان": ("isfahan", "esfahan"),
    "مشهد": ("mashhad",),
    "تبریز": ("tabriz",),
    "شیراز": ("shiraz",),
    "کابل": ("kabul",),
    "هرات": ("herat",),
    "افغانستان": ("afghanistan",),
    "جمهوری": ("jomhuri", "jumhuri"),
    "اسلامی": ("eslami", "islami"),
}

_FA_VOWELS = ("a", "e", "o")
_FA_MAX_VARIANTS = 4


def _fa_units(word: str) -> list[tuple[str, str]]:
    """``word`` (post-F0, one word) → [(kind, latin)], kind in {"C", "V"}. ``ا``/``آ``/``و``/``ی``
    are classified by position. Characters outside the table pass through as ``C`` (digits,
    Latin) so a mixed surface keeps its non-Persian part."""
    units: list[tuple[str, str]] = []
    n = len(word)
    i = 0
    while i < n:
        ch = word[i]
        nxt = word[i + 1] if i + 1 < n else ""
        prev_kind = units[-1][0] if units else ""
        if ch == "آ":
            units.append(("V", "a"))
        elif ch in "اأإ":
            if not units and nxt == "ی":
                units.append(("V", "i"))
                i += 1
            elif not units and nxt == "و":
                units.append(("V", "u"))
                i += 1
            elif not units:
                units.append(("V", "*"))  # word-initial alef: an unwritten short vowel
            else:
                units.append(("V", "a"))
        elif ch in "وؤ":
            if not units or prev_kind == "V" or nxt in ("ا", "ی"):
                units.append(("C", "v"))
            else:
                units.append(("V", "u"))
        elif ch == "ی":
            if not units or prev_kind == "V" or nxt in ("ا", "و"):
                units.append(("C", "y"))
            else:
                units.append(("V", "i"))
        elif ch == "ه" and i == n - 1 and units and prev_kind == "C":
            units.append(("V", "e"))  # word-final silent heh
        elif ch in _FA_GLOTTAL:
            # word-initial before ا/آ: the alef itself opens the slot (عادل → 'adl', not 'aadl')
            if (not units and nxt not in "اآ") or (prev_kind == "C" and nxt in _FA_CONS):
                units.append(("V", "*"))
        elif ch in _FA_CONS:
            units.append(("C", _FA_CONS[ch]))
        elif ch.isdecimal():
            # isdecimal, never isdigit: a superscript / circled digit (¹, ①) is isdigit() but int() refuses it, and that
            # ValueError crashed resolve on any fa surface carrying one (D-581). A non-decimal digit is dropped here.
            units.append(("C", str(int(ch))))
        elif ch.isascii() and ch.isalnum():
            units.append(("C", ch.lower()))
        i += 1
    return units


def _fa_word_generic(word: str, vowel: str) -> str:
    units = _fa_units(word)
    out: list[str] = []
    run = 0  # consecutive consonants emitted since the last vowel
    for idx, (kind, latin) in enumerate(units):
        if kind == "V":
            out.append(vowel if latin == "*" else latin)
            run = 0
            continue
        if latin.isdigit():
            out.append(latin)
            run = 0
            continue
        if run == 2 or (idx == 1 and run == 1):
            out.append(vowel)
            run = 0
        out.append(latin)
        run += 1
    return "".join(out)


def _fa_words(surface: str) -> list[str]:
    from km.common import fa_fold

    # F0 (letters/marks/forms) with ZWNJ → space: the half-space is a word break here.
    view, _ = fa_fold.fold_view(surface, fa_fold.DELTA_FTS_SPLIT)
    return [w for w in _re.split(r"[\s\-_/.,،؛:()«»\"']+", view) if w]


def _fa_word_variants(word: str) -> tuple[str, ...]:
    from km.claims.fa_key import fa_key

    common = _FA_COMMON.get(fa_key(word))
    if common is not None:
        return common
    return tuple(dict.fromkeys(_fa_word_generic(word, v) for v in _FA_VOWELS if word))


def fa_romanize_variants(surface: str) -> tuple[str, ...]:
    """Up to four lowercase ASCII romanisations of an Arabic-script surface, primary first;
    ``()`` when the surface carries no Arabic letter (a Latin/Cyrillic/Han alias must leave the
    column NULL, so the arm can never match same-script text against itself)."""
    from km.claims.fa_key import has_arabic_letter

    if not has_arabic_letter(surface):
        return ()
    per_word = [v for v in (_fa_word_variants(w) for w in _fa_words(surface)) if v and v[0]]
    if not per_word:
        return ()
    width = max(len(v) for v in per_word)
    out: list[str] = []
    for i in range(min(width, _FA_MAX_VARIANTS)):
        joined = " ".join(v[min(i, len(v) - 1)] for v in per_word)
        joined = " ".join(joined.split())
        if joined and joined not in out:
            out.append(joined)
    return tuple(out)


def fa_romanize(surface: str) -> str | None:
    """The PRIMARY romanisation (what ``alias_translit_fa`` stores), or ``None``."""
    v = fa_romanize_variants(surface)
    return v[0] if v else None
