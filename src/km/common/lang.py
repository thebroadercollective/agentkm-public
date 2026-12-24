"""The language registry (E8, spec `docs/plans/evolution-2/e8-e9-language-foundation-design.md` §A1).

ONE definition of what a language *is* for the whole system, and — since the owner ruling of
2026-09-02 (spec §0b) — of how much a language is TRUSTED: :func:`tier_of` derives first_class /
supported / unsupported from ``[languages].first_class``, the per-SCRIPT readiness flags and a
recorded spot-check result. Every site that used to spell ``("en", "ru")`` or a script range
(``[A-Za-zА-Яа-яЁё]``, ``[Ѐ-ӿ]``) consumes this module.
Activating a language is a procedure (registry row → ``km.toml [languages].active`` → the FTS
trigger migration → the D-IMPL-191 demonstration), never a code hunt; the
``lang.registry_lockstep`` health check proves the live trigger matches the active set.

Identity rule (the E8 safety case): with ``active == {"en", "ru"}`` every derived artefact
here equals the pre-registry hard-coded value byte for byte — pinned in
``tests/unit/common/test_lang.py``.

Pure module: no DB, no model, no I/O. ``cfg`` parameters are the ``km.toml`` dict
(``Config.toml``); ``[languages]`` is toml-governed: it is seeded into ``km.config`` as a
NON-admin-editable visibility row like every other toml key, and ``effective_config`` only
overlays ``admin_editable`` rows, so this toml section — not the table — remains authoritative.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from typing import Literal

from km.common.config import ConfigError
from km.common.fa_fold import BIDI_CONTROLS, BIDI_MARKS

__all__ = [
    "BIDI_SKIP_CLASS",
    "COMMON_OPENERS",
    "DEFAULT_ACTIVE",
    "DEFAULT_FIRST_CLASS",
    "DEFAULT_FOREIGN_SCRIPT_SHARE",
    "FASTTEXT_SCRIPTS",
    "HAN_OTHER_VETO_RATIO",
    "KNOWN",
    "LAUNDER_MIN_SCRIPT_CHARS",
    "KNOWN_SCRIPTS",
    "LANGUAGE_READY_OVERRIDE",
    "MAX_RECALL_ONLY_DELTA",
    "REGCONFIG_BY_CODE",
    "SCRIPT_OPENERS",
    "SCRIPT_RANGES",
    "SCRIPT_READINESS",
    "SCRIPT_READY",
    "TIE_BREAK_ORDER",
    "UNIQUE_SCRIPT_OWNER",
    "LanguageSpec",
    "Script",
    "Tier",
    "active",
    "bidi_skip_class",
    "codec_owner",
    "dominant_script",
    "first_class",
    "foreign_script_share",
    "has_letters",
    "is_multibyte_encoding",
    "labels_for_script",
    "language_for_script",
    "legacy_encoding_candidates",
    "nospace_terminator_class",
    "query_detect_extra",
    "script_of",
    "script_of_code",
    "script_shares",
    "script_unit_shares",
    "sentence_opener_class",
    "sentence_split_regex",
    "whitespace_split_branch",
    "whitespace_terminator_class",
    "smoothing_max_distance",
    "smoothing_min_letters",
    "spec",
    "spot_check_chunk_threshold",
    "spot_check_recall_only_delta",
    "spot_check_sample_size",
    "tier_of",
    "word_units",
]


class Script(StrEnum):
    LATIN = "latin"
    CYRILLIC = "cyrillic"
    HAN = "han"
    ARABIC = "arabic"
    OTHER = "other"


@dataclass(frozen=True)
class LanguageSpec:
    code: str
    script: Script
    direction: Literal["ltr", "rtl"]
    whitespace_words: bool
    sentence_terminators: str
    terminator_needs_space: bool
    fasttext_labels: frozenset[str]
    regconfig: str | None
    legacy_encodings: tuple[str, ...]
    romanizer: str | None
    chars_per_word: float
    #: Farsi DESIGN §2.1.2 (B9 F-1): the NAME of the text-layer sanity check a PDF page in this
    #: language's script runs (resolved by ``km.ingest.text_layer.CHECKS``, so the registry stays
    #: import-free of ``km.ingest``). None for every language without one (en/ru/zh/de/es).
    text_layer_check: str | None = None


#: Specs for every KNOWN language. Only ``active()`` ones drive behaviour; the rest exist so
#: activation is a config + migration step (zh: E9 B1; fa: designed, spec §B9).
KNOWN: dict[str, LanguageSpec] = {
    "en": LanguageSpec(
        "en", Script.LATIN, "ltr", True, ".!?…", True, frozenset({"en"}), "english", (), None, 1.0
    ),
    "ru": LanguageSpec(
        "ru",
        Script.CYRILLIC,
        "ltr",
        True,
        ".!?…",
        True,
        frozenset({"ru"}),
        "russian",
        ("cp1251", "koi8-r"),
        "gost_779b",
        1.0,
    ),
    "zh": LanguageSpec(
        "zh",
        Script.HAN,
        "ltr",
        False,
        "。！？；",
        False,
        frozenset({"zh"}),
        None,
        ("gb18030",),
        "pinyin",
        1.7,
    ),
    "fa": LanguageSpec(
        "fa",
        Script.ARABIC,
        "rtl",
        True,
        ".!?؟…",  # `…` added by Farsi DESIGN §2.1.6 (c)
        True,
        frozenset({"fa"}),
        # Farsi DESIGN §2.3(e) (session 141b, FA-1d.1): 'simple' over the fa fold (migration 0065's
        # km.fa_fold / km.fa_fold_solid), in THREE places that km health clause (vi)/(i) keeps in
        # lockstep: this row, REGCONFIG_BY_CODE["fa"] and the SQL km.lang_regconfig map. It also
        # takes fa OFF the bigram path (regconfig None), so activation never demands km.han_bigrams.
        "simple",
        ("cp1256",),
        None,
        1.0,
        text_layer_check="arabic",
    ),
    # OI-394 / W8-1 (D-IMPL-278 decision 2): QUERY-SIDE rows. They exist so
    # [languages].query_detect_extra can name de/es and `detect_query_language` can RETURN
    # them; they are NOT in [languages].active, so no FTS trigger branch, no stemmer
    # migration, no claim-plane or strata-gate effect follows (activating a language is a
    # PROCEDURE, D-IMPL-235). `regconfig` must equal REGCONFIG_BY_CODE's row or km health's
    # lang.registry_lockstep clause (vi) FAILs; migration 0039's SQL map already carries both.
    "de": LanguageSpec(
        "de", Script.LATIN, "ltr", True, ".!?…", True, frozenset({"de"}), "german", (), None, 1.0
    ),
    "es": LanguageSpec(
        "es", Script.LATIN, "ltr", True, ".!?…", True, frozenset({"es"}), "spanish", (), None, 1.0
    ),
}

#: The tie-break rank for language VOTES on the ingestion side (km.ingest.langdetect.LANG_ORDER,
#: km.ingest.chunk._LANG_ORDER): a tie is broken by this order first, then alphabetically, so the
#: pinned `en >= ru -> en` behaviour survives the generalization past two languages.
#:
#: STATED, never derived from :data:`KNOWN` (OI-394, Fable finding 1): while it was
#: `enumerate(KNOWN)`, adding a registry row silently re-ranked tied votes on the CORPUS side —
#: which is exactly what a QUERY-side row (de, es) must not do. A code outside this tuple ranks
#: last and ties alphabetically, as every non-registry label always has. Adding a code here is a
#: deliberate change to ingestion behaviour and needs its own demonstration.
TIE_BREAK_ORDER: tuple[str, ...] = ("en", "ru", "zh", "fa")

DEFAULT_ACTIVE: tuple[str, ...] = ("en", "ru")

#: A paragraph whose WORD UNITS are >= this share in a script uniquely owned by another KNOWN
#: language (HAN→zh, ARABIC→fa) is re-attributed to that language, whatever fastText's top-1
#: says (spec §A2.1 rule R5). Rev 3: nothing is labelled ``foreign`` any more, and the rule keys
#: on ``UNIQUE_SCRIPT_OWNER`` — the KNOWN set — not on the ACTIVE set.
DEFAULT_FOREIGN_SCRIPT_SHARE = 0.30

#: KANA VETO (orchestrator ruling, session 64, inside the owner rule "ja must never become zh").
#: The Han-owned re-attribution of rule R5 fires only when the paragraph's CHARACTER-level
#: ``Script.OTHER`` letter share is <= this ratio times its HAN character share.
#:
#: WHY a second, character-level test is needed on top of the structural ja-exclusion: R5's
#: BL-1 guard drops HAN from the candidate set when fastText's raw label is ``ja``, but a
#: Japanese-titled ENGLISH bibliography line ("- ↑ \"NHKニュース 東北関東大震災(動画)\". …")
#: is labelled ``en``, so the exclusion never applies — and ``script_unit_shares`` DROPS
#: ``Script.OTHER`` by construction, so kana contributes nothing and the title reads as ~0.41
#: pure-Han word units. The E8 §A2 demonstration stopped on exactly 23 such lines.
#: Kana and hangul are ``Script.OTHER`` (no KNOWN language owns them), so their character-level
#: presence NEXT TO Han is the signal that the Han is Japanese or Korean hanja rather than
#: Chinese. Measured 2026-09-02: the 23 stopped lines sit at other/han ~0.44, the real
#: ``ZH_EN_MIXED`` bilingual fixture and pure Chinese at 0.00, Korean hanja at ~7.2.
#: Cited by E9 B1's T-5 leg — change the ratio there, not by editing a call site.
HAN_OTHER_VETO_RATIO = 0.20

#: ABSOLUTE SIZE FLOOR on the minority-script run (orchestrator ruling, session 64). The
#: uniquely-owned-script re-attribution of rule R5 (HAN->zh, ARABIC->fa) fires only when the
#: paragraph carries at least this many LETTERS of that script — counted the way
#: :func:`script_shares` counts (letters only; digits, punctuation and joiners never count) —
#: in ADDITION to the >= ``DEFAULT_FOREIGN_SCRIPT_SHARE`` unit-share bar and the R5a kana veto.
#:
#: WHY an absolute count and not a share: a minority-script run shorter than ~40 letters is a
#: title, a name or a citation fragment. It cannot carry a claim worth re-stratifying, so
#: re-attributing the whole paragraph to it is wrong however large its share of the word-unit
#: mass looks. The mass bar is fooled here because ``script_unit_shares`` weighs a Han run at
#: ~1 unit per 2.5 characters against 1 unit per Latin TOKEN, which inflates a short quoted
#: headline against a long English citation tail: the 10 rows the §A2 demonstration stopped on
#: are kanji-only Japanese headlines of 11-15 Han letters inside English bibliography lines.
#: The OI-262 case is far above the floor (``ZH_EN_MIXED``: 74 Han letters in 562 characters),
#: so the floor costs that fix nothing.
#:
#: A DOMINANCE condition was considered and REJECTED for this job: Latin is character-dominant
#: in the OI-262 fixture too, so keying on dominance would kill the fix it exists to deliver.
LAUNDER_MIN_SCRIPT_CHARS = 40

#: The pinned RU/EN sentence rule (src/km/ingest/chunk.py `_SENT_SPLIT`, post_checks
#: `_SPLIT_RE`'s lookbehind): terminator THEN whitespace — never inside "2.5" or "т.е.".
#: Since Farsi FA-1a.2 the branch is BUILT from the active specs
#: (:func:`whitespace_terminator_class`); this literal is what it builds for en/ru/zh, and stays
#: the identity anchor the pin tests compare against.
_WHITESPACE_BRANCH = r"(?<=[.!?…])\s+"

#: Characters that would change the meaning of a ``[...]`` class if a registry row carried them.
_CLASS_METACHARS = frozenset("]\\^-")

#: The bidi marks (U+200E/F, U+061C) and embedding/override/isolate controls (U+202A–E,
#: U+2066–9) a splitter skips between a terminator and the following whitespace (Farsi DESIGN
#: §2.1.7). Composed into the whitespace branch ONLY while a right-to-left language is active, so
#: the pinned pattern is byte-identical with fa inactive (T-F3). The controls are included under
#: BOTH bidi rules: under Rule K canon keeps them, under Rule S canon never carries them and the
#: class is a no-op on them.
BIDI_SKIP_CLASS = "".join(sorted(BIDI_MARKS | BIDI_CONTROLS))

_MULTIBYTE_ENCODINGS = frozenset({"gb18030", "gbk", "gb2312", "big5", "shift_jis", "euc-kr"})


@lru_cache(maxsize=1)
def _loaded_toml() -> dict:
    """The process's km.toml, loaded once. Consumers with no cfg in hand (post_checks,
    lint, decide) get the DEPLOYED active set, not the code default — a toml change
    reaches them at the standing worker restart, like every other toml key."""
    from km.common.config import load_config

    return load_config().toml


def _languages_section(cfg: dict | None) -> dict:
    if cfg is None:
        cfg = _loaded_toml()
    if not isinstance(cfg, dict):
        return {}
    section = cfg.get("languages", {})
    return section if isinstance(section, dict) else {}


def active(cfg: dict | None = None) -> frozenset[str]:
    """The active language set from ``km.toml [languages].active`` (default en, ru)."""
    codes = _languages_section(cfg).get("active", list(DEFAULT_ACTIVE))
    unknown = sorted(set(codes) - set(KNOWN))
    if unknown:
        raise ConfigError(f"[languages].active names unknown language code(s): {unknown}")
    return frozenset(codes)


def foreign_script_share(cfg: dict | None = None) -> float:
    return float(_languages_section(cfg).get("foreign_script_share", DEFAULT_FOREIGN_SCRIPT_SHARE))


def spec(code: str) -> LanguageSpec:
    return KNOWN[code]


#: Introspectable script ranges (inclusive codepoint pairs). Data, not code, so a later
#: SQL function (E9 `km.han_bigrams`) can be drift-tested against the SAME table.
#:
#: The 2026-09-02 KNOWN GAPS (Fable review m13) are CLOSED here — W8-3 lane Z, OI-271,
#: widened by EXPLICIT codepoint range rather than by block name, because one named block
#: is not all letters:
#:   * Fullwidth Latin — U+FF21–FF3A and U+FF41–FF5A, as TWO ranges. ⚠ NOT U+FF3B–FF40:
#:     ［＼］＾＿｀ are fullwidth PUNCTUATION and stay in ``Script.OTHER``. Fullwidth digits
#:     (U+FF10–FF19) stay OTHER too — they are digits, not a script's letters.
#:   * Latin Extended Additional U+1E00–1EFF (Vietnamese).
#:   * Latin Extended-C U+2C60–2C7F and Extended-D U+A720–A7FF. Extended-B ends at U+024F
#:     and was already inside the base range.
#:   * Cyrillic Extended-B U+A640–A69F.
#: WHAT IS STILL OTHER, on purpose: kana, hangul, Thai, Khmer, Greek and every other script
#: no KNOWN language owns. The kana exclusion is load-bearing — the R5a kana veto
#: (``km.ingest.langdetect._han_relabel_vetoed``) reads the OTHER share beside HAN to refuse
#: relabelling a Japanese line as Chinese, and OI-263's fail-safe floor is defined on
#: all-OTHER sentences.
#: RU/EN identity is by CONSTRUCTION, not by luck: every added range is outside both the
#: Latin and the Cyrillic alphabets RU/EN text is written in, so a RU/EN body's shares
#: cannot move. Demonstrated anyway — the three paired base-vs-HEAD identity legs
#: (``answers-replay``, ``lint-replay``, ``paragraphs``), W8-3 lane Z run root.
SCRIPT_RANGES: dict[Script, tuple[tuple[int, int], ...]] = {
    Script.LATIN: (
        (0x0041, 0x024F),
        (0x1E00, 0x1EFF),  # Latin Extended Additional
        (0x2C60, 0x2C7F),  # Latin Extended-C
        (0xA720, 0xA7FF),  # Latin Extended-D
        (0xFF21, 0xFF3A),  # fullwidth Latin capitals
        (0xFF41, 0xFF5A),  # fullwidth Latin smalls
    ),
    Script.CYRILLIC: (
        (0x0400, 0x052F),
        (0xA640, 0xA69F),  # Cyrillic Extended-B
    ),
    Script.HAN: ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF), (0x20000, 0x2FA1F)),
    Script.ARABIC: (
        (0x0600, 0x06FF),
        (0x0750, 0x077F),
        (0x08A0, 0x08FF),
        (0xFB50, 0xFDFF),
        (0xFE70, 0xFEFF),
    ),
}

#: Scripts some KNOWN language owns. Greek, kana, hangul … are NOT here: a paragraph of
#: English with Greek maths notation must never be demoted to `foreign` (Task 2 rule 4b).
KNOWN_SCRIPTS: frozenset[Script] = frozenset(s.script for s in KNOWN.values())


class Tier(StrEnum):
    """How much trust a language's claims get, DERIVED (never enumerated) from two facts —
    the owner ruling of 2026-09-02, spec §0b/§A1-R3."""

    FIRST_CLASS = "first_class"  # gold-gated: the eval frame measures it ([languages].first_class)
    SUPPORTED = "supported"  # script machinery ready, not first-class
    UNSUPPORTED = "unsupported"  # script machinery not ready


#: Is the deterministic, language-specific machinery for this SCRIPT built and DEMONSTRATED?
#: Flipping one of these is a CODE change with a demonstration (spec §A1-R3), never a ruling and
#: never a config key — which is why it lives here and not in km.toml.
SCRIPT_READY: dict[Script, bool] = {
    Script.LATIN: True,
    Script.CYRILLIC: True,
    # FLIPPED 2026-09-22, session 102 (owner ruling D-IMPL-309, D4 option (a) + D5 option
    # (b)): the E9 B4 machinery is BUILT — W4.1 trigram fence, W4.2 character-level
    # designator veto, and the B5 pinyin arm fenced behind the same predicate. Read the
    # row-4 checklist text below before reading this True as a quality claim.
    Script.HAN: True,
    # open: no Arabic-script name pack. fa is decided PER LANGUAGE (LANGUAGE_READY_OVERRIDE below);
    # the former ZWNJ blocker is closed — typography KEEPS U+200C between Arabic letters (141b).
    Script.ARABIC: False,
    Script.OTHER: False,  # a BUCKET, not a script — never ready by construction
}

#: Farsi DESIGN §2.8, owner ruling F-O5 (b) (R-141b-16): a PER-LANGUAGE readiness override, consulted by
#: :func:`tier_of` BEFORE the script row. It exists because SCRIPT_READY is per SCRIPT: flipping ARABIC would lift
#: ar, ur, ps and every other Arabic-script code to SUPPORTED with no demonstration on their data. A key here
#: replaces its script's row for THAT code only; a code it does not name reads its script row exactly as before.
#: LANDED DARK (session 141b, FA-1d.1): ``fa`` is False, so ``tier_of("fa")`` is UNSUPPORTED as it always was. The
#: flip to True is a CODE change with a demonstration behind it — the fa name pack / trigram reading (TC-FA-5) and
#: the TC-FA-6 spot check (FA-B7) — never a ruling or a config key, the same rule as SCRIPT_READY.
LANGUAGE_READY_OVERRIDE: dict[str, bool] = {
    "fa": False,
}

#: The four things "ready" MEANS, per script — the ruling's named checklist. Read it before
#: flipping a SCRIPT_READY row: each entry says what was built or what is still open.
SCRIPT_READINESS: dict[Script, tuple[str, ...]] = {
    Script.LATIN: (
        "encoding candidates: cp1252 + the cp1251/koi8-r rejection path, bench 24/24 (spec §A4)",
        "letter test: has_letters (str.isalpha) covers Latin-1 and Latin Extended-A (spec §A3)",
        "splitter: the pinned whitespace branch (?<=[.!?...])\\s+ (spec §A5)",
        "trigram sanity: pg_trgm + the certified blocking/decide arms were measured on Latin",
    ),
    Script.CYRILLIC: (
        "encoding candidates: cp1251 + koi8-r, bench 24/24 incl. the OI-79 raw-0xAD case",
        "letter test: has_letters covers A-ya, Yo/yo and extended Cyrillic",
        "splitter: the pinned whitespace branch",
        "trigram sanity: Cyrillic blocking arms + GOST-779B are live and certified. RESIDUAL: "
        "translit._RU_ALPHABET lacks i/yi/ye/g-upturn, so Ukrainian romanization is lossy — it "
        "costs alias recall, it cannot create a false merge (split-over-merge holds)",
    ),
    Script.HAN: (
        "encoding candidates: gb18030 is in the candidate list (spec §A4) — DONE",
        "letter test: has_letters accepts Han; word_units weights it (spec §A3) — DONE",
        "splitter: the no-space terminator branch exists, compiled once zh is active (§A5) — DONE",
        "trigram sanity: DONE 2026-09-22 (session 102, D-IMPL-309) — Han surfaces invert the "
        "trigram geometry (E4 hazard 5, d5 2.2), and BOTH E9 B4 mechanisms are now built: "
        "W4.1, the Han trigram fence at [resolution].han_trgm_floor, applied to the alias "
        "arm AND (D5 option (b), OI-443) to the B5 pinyin arm on the alias's own Han text; "
        "W4.2, per-character Han tokenisation plus the Han-numeral designator veto, which "
        "was INERT on spaceless text until this session. RECORDED, not closed: (1) SR-1's "
        "auto-path false-merge bar is UNREACHABLE BY CONSTRUCTION while the B5 "
        "cross-script cap stands — a Han candidate the pinyin arm out-scores is clamped "
        "below accept_band and never reaches decide's single-accept branch, so the flip "
        "rests on the checklist plus a reachability reading, never on a metric; (2) the E9 "
        "residual (e9-zh-first-class-plan.md:1009) — one differing NON-numeral Han "
        "character at/above accept_band — is open, measured 8/8 on SYNTHESISED 34-character "
        "pairs and 0 on corpus-grounded ones; (3) D5(b) retires the Han->Han homophone "
        "blocking leg (recall only; a Latin pinyin mention still reaches every homophone); "
        "(4) OI-442, the concatenated-pinyin recall gap. PRODUCTION CONSEQUENCE, recorded in "
        "advance: zh is now SUPPORTED, so km health's lang.spot_check_due FAILS BY NAME once "
        "zh crosses [languages].spot_check_chunk_threshold (200 chunks) — correct behaviour on "
        "a supported-but-unchecked language, discharged by the ordered D3(b) Fable-silver zh "
        "spot check (n ~ 150, D-IMPL-235 shape), never investigated as an incident. Evidence: "
        "eval/reports/session-102/zh-rehearsal/row3/",
    ),
    Script.ARABIC: (
        "encoding candidates: cp1256 is in the candidate list — DONE",
        "letter test: has_letters accepts Arabic — DONE",
        "splitter: '.!?arabic-question-mark', whitespace branch — DONE",
        "trigram sanity: OPEN — no Arabic-script name pack, no measured trigram behaviour (the fa "
        "reading is TC-FA-5). CLOSED since session 141b: typography keeps ZWNJ U+200C between "
        "Arabic letters, where it is orthographic in Persian (OI-270 hook F-2)",
    ),
    Script.OTHER: (
        "OTHER is the catch-all for every script SCRIPT_RANGES does not enumerate (Greek, kana, "
        "hangul, Thai, Devanagari, Hebrew, ...).",
        "Promoting one of them means ADDING a Script member with its codepoint ranges,",
        "filling in its four checklist rows, and running the spec-A2 demonstration —",
        "which is the ruling's 'someone checks their machinery'. It is never ready as a bucket.",
    ),
}


def _build_fasttext_scripts() -> dict[str, frozenset[Script]]:
    from km.common import lang_labels as _L

    table: dict[str, frozenset[Script]] = {}
    for code in _L.LATIN_LABELS:
        table[code] = frozenset({Script.LATIN})
    for code in _L.CYRILLIC_LABELS:
        table[code] = frozenset({Script.CYRILLIC})
    for code in _L.BISCRIPT_CYRILLIC_LATIN_LABELS:
        table[code] = frozenset({Script.CYRILLIC, Script.LATIN})
    for code in _L.BISCRIPT_LATIN_ARABIC_LABELS:
        table[code] = frozenset({Script.LATIN, Script.ARABIC})
    for code in _L.HAN_LABELS:
        table[code] = frozenset({Script.HAN})
    for code in _L.HAN_PLUS_OTHER_LABELS:
        table[code] = frozenset({Script.HAN, Script.OTHER})
    for code in _L.ARABIC_LABELS:
        table[code] = frozenset({Script.ARABIC})
    for code in _L.OTHER_SCRIPT_LABELS:
        table[code] = frozenset({Script.OTHER})
    return table


#: Every lid.176 label -> the scripts whose PRESENCE makes that label credible (spec §A2.1 R4).
FASTTEXT_SCRIPTS: dict[str, frozenset[Script]] = _build_fasttext_scripts()

#: Precedence for script_of_code: a label's PRIMARY script is the first of these it carries.
#: HAN before OTHER is what makes `ja` a HAN-script language (and therefore unsupported for the
#: same reason zh is) rather than falling into the OTHER bucket.
_PRIMARY_SCRIPT_ORDER: tuple[Script, ...] = (
    Script.HAN,
    Script.ARABIC,
    Script.CYRILLIC,
    Script.LATIN,
    Script.OTHER,
)

#: ISO code -> Postgres text-search config. MEASURED against this cluster 2026-09-02:
#: `select cfgname from pg_ts_config` returns 29 rows = 'simple' + these 28. A code that is
#: ABSENT keeps the FTS trigger's russian||english union (spec §A2.6) — deliberately, because
#: that is what those chunks get today and it is strictly more recall than 'simple'.
#: km health's lang.registry_lockstep asserts the LIVE km.lang_regconfig() agrees with this map.
REGCONFIG_BY_CODE: dict[str, str] = {
    "ar": "arabic",
    "hy": "armenian",
    "eu": "basque",
    "ca": "catalan",
    "da": "danish",
    "nl": "dutch",
    "en": "english",
    "fi": "finnish",
    "fr": "french",
    "de": "german",
    "el": "greek",
    "hi": "hindi",
    "hu": "hungarian",
    "id": "indonesian",
    "ga": "irish",
    "it": "italian",
    "lt": "lithuanian",
    "ne": "nepali",
    "no": "norwegian",
    "pt": "portuguese",
    "ro": "romanian",
    "ru": "russian",
    "sr": "serbian",
    "es": "spanish",
    "sv": "swedish",
    "ta": "tamil",
    "tr": "turkish",
    "yi": "yiddish",
    # Farsi DESIGN §2.3(e) (session 141b, FA-1d.1): the ONE non-stemmer row. Persian has no Postgres
    # stemmer; its FTS branch indexes 'simple' over km.fa_fold / km.fa_fold_solid (migration 0065),
    # never the russian||english union. keyword_langs.keyword_form fences fa to None while fa is not an
    # ENABLED keyword language; enabled (R-142-23, with the first-class change) its form is the fold, never
    # this bare 'simple' (session 142 lane fa-search, D-FASEARCH-1).
    "fa": "simple",
}

#: Scripts that identify NO language on their own: Latin and Cyrillic are each written by dozens
#: of languages in the wild (the fact that KNOWN happens to carry exactly one of each today is an
#: accident of the registry's size, not a property of the script), and OTHER is a bucket. The
#: pinned :func:`language_for_script` has always spelled this list inline; it is a constant here
#: so the two owner helpers cannot drift apart.
_AMBIGUOUS_SCRIPTS: frozenset[Script] = frozenset({Script.LATIN, Script.CYRILLIC, Script.OTHER})

#: KNOWN scripts owned by EXACTLY ONE known language, regardless of what is ACTIVE:
#: {HAN: 'zh', ARABIC: 'fa'}. LATIN and CYRILLIC are shared by many languages and own nothing,
#: which is what makes Task 2's laundering rule inert on RU/EN input and independent of the
#: active set (`language_for_script` below answers the DIFFERENT, active-keyed question, and its
#: contract is pinned — do not merge the two).
UNIQUE_SCRIPT_OWNER: dict[Script, str] = {
    script: owners[0]
    for script, owners in (
        (s, sorted(code for code, sp in KNOWN.items() if sp.script is s))
        for s in KNOWN_SCRIPTS
        if s not in _AMBIGUOUS_SCRIPTS
    )
    if len(owners) == 1
}

DEFAULT_FIRST_CLASS: tuple[str, ...] = ("en", "ru")
DEFAULT_SPOT_CHECK_CHUNK_THRESHOLD = 200
DEFAULT_SPOT_CHECK_SAMPLE_SIZE = 150

#: Ceiling on the RECALL-ONLY arm's δ (OI-342). There is deliberately no DEFAULT beside it: the
#: arm's δ is a km.toml fact and an ABSENT key means the arm is OFF, so a code default would be a
#: second, invisible way of turning it on. 0.5 rather than 1.0 because both spot-check metrics
#: live in [0, 1] — a δ at or near 1.0 is an arm that can never fire (review r1 NOTE 9).
MAX_RECALL_ONLY_DELTA = 0.5
DEFAULT_SMOOTHING_MAX_DISTANCE = 2
DEFAULT_SMOOTHING_MIN_LETTERS = 5


def first_class(cfg: dict | None = None) -> frozenset[str]:
    """The GOLD-GATED languages (``km.toml [languages].first_class``, default en, ru).

    NOT the same question as :func:`active`. ``active`` is "which languages does the code have
    wiring for" (splitter branches, FTS branches, qlang, answer maps); ``first_class`` is "which
    languages does gold measure". E9 B1 flips ``active`` for zh long before ``first_class`` does,
    and the eval-frame lockstep check keys on THIS one.

    Validates exactly like :func:`active` (Fable review m6): without the check a typo
    (``first_clas = ["en","ru"]``, or ``["en","rus"]``) silently un-first-classes a language,
    which moves ``mixed``, the tier and the eval frame at once — the worst possible silent
    config error.
    """
    codes = _languages_section(cfg).get("first_class", list(DEFAULT_FIRST_CLASS))
    unknown = sorted(set(codes) - set(KNOWN))
    if unknown:
        raise ConfigError(f"[languages].first_class names unknown language code(s): {unknown}")
    return frozenset(codes)


def script_of_code(code: str) -> Script | None:
    """The PRIMARY script of a lid.176 label, or None for a code no table places.

    None is the fail-safe answer: :func:`tier_of` reads it as UNSUPPORTED. The retired legacy
    label ``foreign`` (spec §A2.4) and the frame-only labels ``und``/``mixed`` all land here.
    """
    scripts = FASTTEXT_SCRIPTS.get(code)
    if not scripts:
        return None
    for script in _PRIMARY_SCRIPT_ORDER:
        if script in scripts:
            return script
    return None


def tier_of(
    code: str,
    *,
    cfg: dict | None = None,
) -> Tier:
    """The language's trust tier, DERIVED from two facts (owner ruling 2026-09-02, spec §A1-R3).

    1. first_class(cfg) member              -> FIRST_CLASS
    2. no script placeable for the code     -> UNSUPPORTED  (fail-safe)
    3. its script's machinery is not ready  -> UNSUPPORTED  (LANGUAGE_READY_OVERRIDE[code], when
                                               present, replaces the script row for that code)
    4. otherwise                            -> SUPPORTED

    Pure: no recorded gate row is read here. A failing spot check demotes a SUPPORTED language in
    :func:`km.claims.strata.stratum_decision`, when every measured type of it fails (OI-265 (c)).
    """
    if code in first_class(cfg):
        return Tier.FIRST_CLASS
    script = script_of_code(code)
    if script is None:
        return Tier.UNSUPPORTED
    # Farsi F-O5 (b): a per-language override replaces the script row for the code it names only.
    if not LANGUAGE_READY_OVERRIDE.get(code, SCRIPT_READY[script]):
        return Tier.UNSUPPORTED
    return Tier.SUPPORTED


#: OI-336 (absorbing OI-282 + OI-324) — the labeller floor's share, on WORD-UNIT shares.
#: 0.30 is the value the row's own reading used ("HAN+ARABIC share >= 0.30 on the chunk",
#: measured on ``ar.pdf`` seq 148/393 at 0.63 / 0.41 through the E4 sheet's
#: ``script_unit_shares``). A named module constant, NOT a km.toml lever: a lever value is a
#: deploy (W8-3 changes none) and a new key would be dead code until W8-4 step 2.
UNIQUE_SCRIPT_OWNER_FLOOR = 0.30


#: OI-336, W8-4 step 5 row B — the THREE named predicates the veto can run, selected by
#: ``rule=``. They exist so the paragraph-vote census can measure the SAME function under the
#: arm it names, instead of re-deriving the vote (the session-94 approximation this row exists
#: to replace).
#:
#: * ``"pre_wiring"`` — the PARAMETER DEFAULT and the predicate production ran BEFORE the
#:   W8-4 step-5 wiring. It binds to the SAME implementation as ``"round2"``, and that
#:   identity is pinned by test. ⚠ It was called ``"production"`` until the round-1 review
#:   (F1): since the wiring commit production runs ``corrected``, so a key named "production"
#:   named the predicate whose demonstration FAILED — a name that does not name its referent,
#:   and the trap a NEXT caller passing ``body=`` without ``rule=`` would fall into. The
#:   DEFAULT is deliberately NOT ``corrected``: "a default is not a decision", and the
#:   production call site names its arm explicitly (pinned by test);
#: * ``"round2"`` — the same predicate under the name the session-94 reading gives it
#:   (dominance gate on branch (b) only, refusal ``und``). It is the KNOWN-WORSE arm of the
#:   D-IMPL-191 demonstration;
#: * ``"corrected"`` — the rule pre-registered at ``docs/plans/wave-8/w8-3/lane-Z-plan.md``
#:   §2.6a, TRANSCRIBED and never re-fitted.
VetoRule = Literal["pre_wiring", "round2", "corrected"]


def _owned_script(
    unit_shares: dict[Script, float], floor: float
) -> tuple[Script, str] | tuple[None, None]:
    """The uniquely-owned script clearing ``floor`` with the highest unit share (ties by
    script name, so the result is deterministic), or ``(None, None)``."""
    owned = [
        (script, owner)
        for script, owner in UNIQUE_SCRIPT_OWNER.items()
        if unit_shares.get(script, 0.0) >= floor
    ]
    if not owned:
        return (None, None)
    owned.sort(key=lambda so: (-unit_shares.get(so[0], 0.0), so[0].value))
    return owned[0]


def _strictly_dominant(unit_shares: dict[Script, float], script: Script) -> bool:
    """Is ``script`` the SOLE top unit share? **A TIE IS NOT DOMINANCE** (lane-Z plan §2.6a,
    work review P2-MINOR-1): a ``max`` with a name tie-break makes dominance
    label-language-ASYMMETRIC — at 0.50/0.50 Latin beats Han but Han beats Cyrillic, so the
    same chunk shape would classify differently by the OTHER script's name. The census's own
    class predicate (``scripts/w8-3-laneZ/oi336_label_census.py``) reads it exactly this way.
    """
    if not unit_shares:
        return False
    top = max(unit_shares.values())
    winners = [s for s, v in unit_shares.items() if v == top]
    return len(winners) == 1 and winners[0] is script


def _veto_round2(
    unit_shares: dict[Script, float],
    char_shares: dict[Script, float],
    votes: Mapping[str, int],
    winner: str,
    *,
    active_codes: frozenset[str],
    floor: float,
    kana_veto: Callable[[dict[Script, float]], bool] | None,
) -> str | None:
    """The predicate as W8-3 lane Z landed it (round 2) — production's predicate BEFORE the
    W8-4 step-5 wiring, and the parameter default.

    (a) the highest-voted label whose own script IS the owned script — **no dominance gate**;
    (b) the owner's code, ONLY IF the owned script DOMINATES, that owner is active and the
        R5a kana veto does not refuse;
    (c) ``und``.

    ⚠ The dominance clause on (b) was ADDED AFTER the first demonstration FAILED its
    pre-registered "RU/EN chunks moved = 0" — a post-hoc change to the predicate, recorded as
    one (``eval/reports/session-94/w8-3/lane-Z/oi336/demonstration-round1-FAILED.json``).
    Without it, branch (b) relabelled EIGHT English prose chunks of 2,197-3,043 characters
    carrying a Han unit share of 0.31-0.43 as ``zh``. It did not fix the READING: the second
    round still moved 17 RU/EN chunks, because branch (a) has no gate at all and branch (c)
    demotes to ``und``. Re-measured on the PARAGRAPH-VOTE substrate at W8-4 step 5 it moves 17
    again, 14 of them in the registered ``minority_owned`` class
    (``eval/reports/session-101/step5/oi336/demonstration.json``,
    ``RU_EN_by_class_by_arm.round2``) — which is why it is kept CALLABLE as the known-worse arm
    and is never repaired.
    """
    script, owner = _owned_script(unit_shares, floor)
    if script is None or owner is None:
        return None

    if script_of_code(winner) is script:
        return None  # the winner already speaks the owned script

    # (a) the highest-voted label whose script IS the owned script
    candidates = [(code, n) for code, n in votes.items() if script_of_code(code) is script]
    if candidates:
        return max(candidates, key=lambda kv: (kv[1], kv[0]))[0]

    # (b) the owner's code, only if the owned script DOMINATES, the owner is active, and the
    #     kana veto does not refuse. ⚠ `max` with a name tie-break: a TIE counts as dominance
    #     here, which is the asymmetry `_strictly_dominant` refuses. Kept verbatim — this arm
    #     is the known-worse case and is never repaired.
    dominant = (
        max(unit_shares.items(), key=lambda kv: (kv[1], kv[0].value))[0] if unit_shares else None
    )
    if dominant is script and owner in active_codes and not (kana_veto and kana_veto(char_shares)):
        return owner

    # (c)
    return "und"


def _veto_corrected(
    unit_shares: dict[Script, float],
    char_shares: dict[Script, float],
    votes: Mapping[str, int],
    winner: str,
    *,
    active_codes: frozenset[str],
    floor: float,
    kana_veto: Callable[[dict[Script, float]], bool] | None,
) -> str | None:
    """THE CORRECTED RULE, transcribed from its pre-registration
    (``docs/plans/wave-8/w8-3/lane-Z-plan.md`` §2.6a) and NOT re-fitted here:

    > A uniquely-owned script that is a MINORITY of the chunk's word units never renames the
    > chunk. With the floor unchanged at 0.30:
    >
    > * the veto fires only when the owned script's unit share >= floor **and** that script is
    >   the chunk's DOMINANT script — the gate applies to branch (a) as well as (b);
    > * owned script present but not dominant ⇒ ``None``, the label stands. Never ``und``;
    > * a TIE is NOT dominance;
    > * branch (c) ``und`` is reserved for dominant-owned cases where the owner is inactive or
    >   the kana veto refuses.

    The floor, the owner map and the kana gate are untouched: the ONLY differences from
    :func:`_veto_round2` are the dominance gate's position (before branch (a) rather than
    inside branch (b)), its tie handling, and the non-dominant refusal being ``None`` rather
    than ``und``. ``und`` is a demotion — advisory claims, the ``und`` FTS branch, an OI-42
    fail-safe cell — and an English document that quotes Chinese is an ENGLISH chunk.
    """
    script, owner = _owned_script(unit_shares, floor)
    if script is None or owner is None:
        return None

    if script_of_code(winner) is script:
        return None  # the winner already speaks the owned script

    # THE GATE, on branch (a) as well as (b): a minority owned script never renames the chunk.
    if not _strictly_dominant(unit_shares, script):
        return None

    # (a) the highest-voted label whose script IS the owned script
    candidates = [(code, n) for code, n in votes.items() if script_of_code(code) is script]
    if candidates:
        return max(candidates, key=lambda kv: (kv[1], kv[0]))[0]

    # (b) the owner's code, if that owner is active and the kana veto does not refuse
    if owner in active_codes and not (kana_veto and kana_veto(char_shares)):
        return owner

    # (c) `und` — reserved for a DOMINANT owned script whose owner is inactive (ar.pdf, `fa`)
    #     or whose kana veto refuses (ja.pdf). Reaching it means dominance was established.
    return "und"


#: The selector's table. ``"pre_wiring"`` and ``"round2"`` bind to ONE implementation, by fact
#: and not by convenience: round 2 IS what production ran before the W8-4 step-5 wiring.
UNIQUE_SCRIPT_OWNER_VETO_RULES: dict[
    str,
    Callable[..., str | None],
] = {
    "pre_wiring": _veto_round2,
    "round2": _veto_round2,
    "corrected": _veto_corrected,
}


def unique_script_owner_veto(
    unit_shares: dict[Script, float],
    char_shares: dict[Script, float],
    votes: Mapping[str, int],
    winner: str,
    *,
    active_codes: frozenset[str],
    floor: float = UNIQUE_SCRIPT_OWNER_FLOOR,
    kana_veto: Callable[[dict[Script, float]], bool] | None = None,
    rule: VetoRule = "pre_wiring",
) -> str | None:
    """OI-336: the unique-script-owner veto — ONE labeller floor, of which OI-282's
    script-blind tie-break and OI-324's short-CJK heading are the two special cases.

    Returns the code the label must BECOME, or ``None`` when the label stands.

    Fires when a UNIQUELY-owned script's **word-unit** share reaches ``floor`` and the
    winning vote's script is a different one. ``rule`` selects WHICH predicate decides —
    see :data:`UNIQUE_SCRIPT_OWNER_VETO_RULES`; the default is production's.

    **Branch (b) is kana-gated on measured evidence, and that gate is load-bearing.**
    ``UNIQUE_SCRIPT_OWNER`` owns HAN for ``zh`` and ARABIC for ``fa``, so an ungated
    "return the owner" rule labels the Japanese heading ``付録６ 国際標準に準拠するための留意点``
    **zh** — re-creating one stage later exactly the laundering
    :func:`km.ingest.langdetect._han_relabel_vetoed` refuses at paragraph level — and labels an
    Arabic bilingual header **fa**. Measured, both:
    ``eval/reports/session-94/w8-3/lane-Z/probes/p3_veto.txt``.

    **The two measures are different on purpose.** The FLOOR reads the word-unit shares,
    matching the E4 sheet the 0.30 was read through; the kana gate reads the CHARACTER shares,
    because the unit measure is blind to kana — on that heading the unit shares read han 1.00
    while the character shares read han 0.647 / other 0.353. Conflating them re-opens the
    laundering. Every rule keeps BOTH measures.

    When TWO uniquely-owned scripts both clear the floor, the one with the HIGHER unit share is
    the owned script (ties broken by script name, so the result is deterministic).

    ``kana_veto`` is injected rather than imported: this module may not import
    ``km.ingest`` (layering). ``None`` means the gate is not applied, which is the
    fail-OPEN direction and is never what production passes.
    """
    try:
        impl = UNIQUE_SCRIPT_OWNER_VETO_RULES[rule]
    except KeyError:
        raise ValueError(
            f"unknown unique_script_owner_veto rule {rule!r}; "
            f"known: {sorted(UNIQUE_SCRIPT_OWNER_VETO_RULES)}"
        ) from None
    return impl(
        unit_shares,
        char_shares,
        votes,
        winner,
        active_codes=active_codes,
        floor=floor,
        kana_veto=kana_veto,
    )


def unique_owner_of_script(script: Script) -> str | None:
    """The single KNOWN language owning ``script``, or None when the script is shared (LATIN,
    CYRILLIC) or unowned. Active-set independent, by design."""
    return UNIQUE_SCRIPT_OWNER.get(script)


@lru_cache(maxsize=1)
def labels_for_script() -> dict[Script, frozenset[str]]:
    """script -> the lid.176 labels written ONLY in that script — the inverse of
    ``FASTTEXT_SCRIPTS``, for ``parse.detect_text_encoding``'s "does lid.176 read this decode as
    a language in the codec owner's script?" test (spec §A4).

    'Only' is load-bearing: a bi-script label (``sr``, ``kk``, ``mn``) confirms neither script's
    codec, and ``ja`` confirms neither HAN nor OTHER. ``Script.LATIN`` maps to a large set here,
    which is correct for the confirmation test and is NOT the same thing as making cp1252
    confirmable — see :func:`codec_owner`.
    """
    out: dict[Script, set[str]] = {s: set() for s in Script}
    for code, scripts in FASTTEXT_SCRIPTS.items():
        if len(scripts) == 1:
            out[next(iter(scripts))].add(code)
    return {s: frozenset(codes) for s, codes in out.items()}


def codec_owner(enc: str) -> str | None:
    """The KNOWN language whose ``legacy_encodings`` carry ``enc``, or None.

    The Rev-3 rule, decided once (Fable review M3-5): **a legacy codec is confirmable only when
    a KNOWN language owns it.** ``cp1252`` owns none — :func:`legacy_encoding_candidates` appends
    it as the Western fallback — so it stays plausibility-only, and no KNOWN language carries a
    Latin legacy codec today, so §A4's measured decoder behaviour is unchanged. The day one is
    added (``cp1250`` for ``pl``, say) confirmation turns on for that codec and only that codec.
    """
    for code, sp in KNOWN.items():
        if enc in sp.legacy_encodings:
            return code
    return None


#: Characters that may OPEN a sentence, per script — the lookahead half of the post-check's split
#: rule (``post_checks._SPLIT_OPENER``). Data, not a literal buried in a regex, because the pinned
#: ``[A-ZА-ЯЁ«"\d]`` silently refuses to split before ``Ä É Ø Å Ł Ž`` (de/fr/da/pl/cs) or
#: ``Є І Ї Ґ`` (uk) — an uncited sentence then merges into a cited neighbour and passes
#: (Fable review M3-2).
#: ⚠ DERIVED, never written by hand. Fable review M6, verified: hand-written ranges (``Ā-ſ`` =
#: Latin Extended-A, ``Ѡ-ҁ`` and ``Ҋ-ӿ`` = extended Cyrillic) alternate UPPER and lower case
#: codepoint by codepoint, so ``ł ś ž ґ`` all matched them. A lowercase word after ``". "`` —
#: ``z. B. łatwo …`` — would then OPEN a split, a fail-OPEN in the opposite direction to the one
#: §A3 accepts. So the class is built from SCRIPT_RANGES filtered by ``str.isupper``, and tested
#: over the WHOLE range, not by sampling.
def _upper_class(script: Script) -> str:
    """Compress ``SCRIPT_RANGES[script]`` down to its uppercase codepoints, as regex class
    ranges."""
    out: list[str] = []
    for lo, hi in SCRIPT_RANGES.get(script, ()):
        start: int | None = None
        for cp in range(lo, hi + 2):
            is_upper = cp <= hi and chr(cp).isupper()
            if is_upper and start is None:
                start = cp
            elif not is_upper and start is not None:
                out.append(chr(start) if start == cp - 1 else f"{chr(start)}-{chr(cp - 1)}")
                start = None
    return "".join(out)


def _letter_class(script: Script) -> str:
    """Compress ``SCRIPT_RANGES[script]`` down to its LETTER codepoints (``str.isalpha``, i.e.
    general category L*), as regex class ranges — the opener rule for a caseless script."""
    out: list[str] = []
    for lo, hi in SCRIPT_RANGES.get(script, ()):
        start: int | None = None
        for cp in range(lo, hi + 2):
            is_letter = cp <= hi and chr(cp).isalpha()
            if is_letter and start is None:
                start = cp
            elif not is_letter and start is not None:
                out.append(chr(start) if start == cp - 1 else f"{chr(start)}-{chr(cp - 1)}")
                start = None
    return "".join(out)


SCRIPT_OPENERS: dict[Script, str] = {
    # Measured: 144 Latin ranges (starting with the contiguous "A-Z") and 100 Cyrillic ranges.
    # Titlecase letters (`ǅ` U+01C5) are `isupper() == False` and are therefore excluded —
    # deliberate, and the fail-SAFE direction (they do not open a split, as today).
    Script.LATIN: _upper_class(Script.LATIN),
    Script.CYRILLIC: _upper_class(Script.CYRILLIC),
    Script.HAN: "",  # no case distinction; the no-space terminator branch opens the split
    # Caseless script (Farsi DESIGN §2.1.6 (b)): ANY letter of the script opens a sentence. The
    # class is the script's letters only (marks, digits, punctuation excluded), so it equals
    # km.common.fa_fold.ARABIC_LETTER over the same blocks.
    Script.ARABIC: _letter_class(Script.ARABIC),
    Script.OTHER: "",
}

#: The script-agnostic openers every language shares: quote marks and digits (the pinned tail of
#: ``post_checks._SPLIT_OPENER``).
COMMON_OPENERS = '«"\\d'


def sentence_opener_class(cfg: dict | None = None) -> str:
    """The regex character class (WITHOUT brackets) a sentence may open with, for the ACTIVE
    languages plus the shared quote/digit openers.

    IDENTITY IS NOT CLAIMED and must not be: with ``active == {en, ru}`` this returns every
    UPPERCASE codepoint of the Latin (U+0041–U+024F) and Cyrillic (U+0400–U+052F) ranges plus
    ``«"\\d``, which is WIDER than the pinned ``A-ZА-ЯЁ«"\\d``. The drift is deliberate and
    fail-SAFE in exactly the §A3 direction: a sentence opening ``Ørsted`` or ``Émile`` becomes a
    sentence the citation post-check can see, where today it is swallowed into its predecessor
    and inherits its citation. Ё (U+0401) is inside the Cyrillic range, so nothing that splits
    today stops splitting. It is wider ONLY in the uppercase direction: no lowercase letter opens
    a split here, today or after (Fable review M6).
    """
    scripts = {KNOWN[c].script for c in sorted(active(cfg))}
    return "".join(SCRIPT_OPENERS[s] for s in Script if s in scripts) + COMMON_OPENERS


def spot_check_chunk_threshold(cfg: dict | None = None) -> int:
    """Chunks of ONE language in the corpus above which a silver spot check is DUE (spec §A6.3).
    Change-triggered, never recurring: ``km health``'s lang.spot_check_due NOTIFIES; it never
    degrades anything by itself (D-IMPL-200)."""
    return int(
        _languages_section(cfg).get(
            "spot_check_chunk_threshold", DEFAULT_SPOT_CHECK_CHUNK_THRESHOLD
        )
    )


def spot_check_sample_size(cfg: dict | None = None) -> int:
    """Claims per language drawn for the Fable-silver spot check (spec §A6.3)."""
    return int(
        _languages_section(cfg).get("spot_check_sample_size", DEFAULT_SPOT_CHECK_SAMPLE_SIZE)
    )


def spot_check_recall_only_delta(cfg: dict | None = None) -> float | None:
    """The RECALL-ONLY demotion arm of the spot check, or ``None`` when it is DARK (OI-342).

    Ruling R-2 (D-IMPL-235) demotes a language only when BOTH metrics sit more than δ = 0.10
    below the matched control. The owner ruling of 2026-09-11 adds a second, pre-registered
    arm: a recall shortfall of more than THIS value below the control demotes on its own,
    because an extractor that misses facts is not made trustworthy by being faithful about the
    ones it does emit.

    **ABSENT means OFF** — there is no code default standing in for the number, so removing the
    key turns the arm off with no code change. **The deployed value is 0.20** (owner ruling,
    2026-09-11). It is 0.20 and not the 0.15 first put because at 0.15 the arm fires on the
    E-final German reading (recall 0.4303 vs control 0.5981 = 0.1678 below it) whose two rows are
    already recorded PASSING — lighting it there would demote German, and sweep every ``de`` cell
    advisory, by a rule written after those numbers were known. 0.20 is a pre-registered
    CONVENTION, not a measured noise floor; the composition-matched control filed as OI-342's
    follow-up is what should re-derive it.

    Like every other ``[languages]`` key this is TOML-GOVERNED, never admin-editable
    (D-IMPL-235): the ``km.config`` mirror is visibility only. A value outside
    ``(0, MAX_RECALL_ONLY_DELTA]`` is REFUSED rather than clamped — a mis-typed ``0`` or ``15``
    would make the arm silently never fire (or always fire), which is the failure mode a gate
    rule may not have. **The ceiling is 0.5, not 1.0** (review r1 NOTE 9): both metrics live in
    [0, 1], so a δ at or near 1.0 is a DEAD arm that can never fire — the same silent failure
    wearing a legal-looking number.
    """
    raw = _languages_section(cfg).get("spot_check_recall_only_delta")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        raise ConfigError(
            f"[languages].spot_check_recall_only_delta is not a number: {raw!r}. A QUOTED value "
            'is a TOML string, not a float — write 0.20, never "0.20"; `float()` would accept '
            "the string and hide the typo."
        )
    value = float(raw)
    if not 0.0 < value <= MAX_RECALL_ONLY_DELTA:
        raise ConfigError(
            f"[languages].spot_check_recall_only_delta must be in (0, {MAX_RECALL_ONLY_DELTA}]; "
            f"got {value!r}. It is a shortfall BELOW the matched control, not an absolute bar, "
            "and both metrics live in [0, 1] — a delta at or near 1.0 is an arm that can never "
            "fire. Remove the key to turn the recall-only arm off deliberately."
        )
    return value


def query_detect_extra(cfg: dict | None = None) -> tuple[str, ...]:
    """Languages ``detect_query_language`` may NAME, beyond ``first_class()`` (OI-394, W8-1).

    The owner's bar for the retrieval surge (D-IMPL-278 decision 2) is query-language
    agnostic: a German question gets a German answer. Today the query-language contract folds
    every label outside ``first_class()`` to ``und``, so the language-policy check has no named
    language to compare against and the abstain template answers in English. This lever widens
    the fold — **and nothing else**. It is NOT activation: nothing here reaches
    ``[languages].active``, the FTS trigger, the claim plane or ``km.strata_gates``
    (activating a language is a PROCEDURE, D-IMPL-235).

    **ABSENT means the empty tuple** — the five-valued contract ``{ru, en, zh, mixed, und}``,
    byte for byte. There is deliberately no code default: the widened contract is a km.toml
    fact, and a default would be a second, invisible way of turning it on.

    Like every other ``[languages]`` key it is TOML-GOVERNED, never admin-editable
    (D-IMPL-235): ``languages.`` is not an ``ADMIN_EDITABLE_PREFIX``, so the ``km.config``
    mirror is visibility only and an admin PUT can never widen the contract. It is read
    through the process-lifetime ``_loaded_toml`` cache, so it reaches ``km-api`` and the
    workers only at the standing restart.

    Every member is REFUSED rather than ignored, because each bad value fails silently in a
    different, unreadable way: a non-list ``"de"`` would iterate as characters; a code outside
    :data:`KNOWN` is a typo that would widen the contract with a label the composer and the
    abstain map cannot answer in; a code already in ``first_class()`` is redundant and would
    hide such a typo beside it; a DUPLICATE is a merge artefact that makes the declared list
    disagree with the set the fold uses.

    Two refusals are load-bearing rather than hygienic (Fable round 1, finding 2):

    * **an ``active()`` member** — ``zh`` in this fold is precisely the E9 B1 deviation-D8 leak
      that ``qlang``'s fall-through exists to keep closed: a confident fastText ``zh`` on a
      query carrying NO Han is incredible by construction, and naming it here would set
      ``answers.answer_language = 'zh'`` and answer a non-Chinese question in Chinese. An
      active language enters the query contract through ``first_class``, never through here.
    * **a code whose :func:`tier_of` is not SUPPORTED** (this subsumes the scriptless case) —
      an UNSUPPORTED code has no ready script machinery, so the detector cannot be trusted on
      it and neither the composer instruction map nor the abstain map has a row for it; naming
      it would re-create, for the next code, exactly the ``query_language``/``answer_language``
      lie this lever exists to remove. The complementary check — that every member actually HAS
      both of those rows — lives in ``km health``'s ``lang.registry_lockstep``, because this
      module may not import ``km.retrieval`` (layering).
    """
    raw = _languages_section(cfg).get("query_detect_extra")
    if raw is None:
        return ()
    if isinstance(raw, str) or not isinstance(raw, list | tuple):
        raise ConfigError(
            f"[languages].query_detect_extra is not a list of language codes: {raw!r}. "
            'Write query_detect_extra = ["de", "es"] — a bare string would iterate as '
            "characters."
        )
    codes = tuple(raw)
    non_str = [c for c in codes if not isinstance(c, str)]
    if non_str:
        raise ConfigError(
            f"[languages].query_detect_extra holds non-string member(s): {non_str!r}."
        )
    unknown = sorted(set(codes) - set(KNOWN))
    if unknown:
        raise ConfigError(
            f"[languages].query_detect_extra names unknown language code(s): {unknown}. "
            "A query language must have a registry row (km.common.lang.KNOWN) before the "
            "detector may return it."
        )
    duplicates = sorted({c for c in codes if codes.count(c) > 1})
    if duplicates:
        raise ConfigError(
            f"[languages].query_detect_extra repeats code(s): {duplicates}. A duplicate makes "
            "the declared list disagree with the set the fold uses; it is a merge artefact, "
            "not a stronger declaration."
        )
    gold = first_class(cfg)
    redundant = sorted(set(codes) & gold)
    if redundant:
        raise ConfigError(
            f"[languages].query_detect_extra names first-class code(s): {redundant}. "
            "Those are already in the fold; listing them is redundant and would hide a typo "
            "in the same list."
        )
    activated = sorted(set(codes) & active(cfg))
    if activated:
        raise ConfigError(
            f"[languages].query_detect_extra names ACTIVE code(s): {activated}. An active "
            "language enters the query contract through [languages].first_class, never through "
            "this lever: naming zh here re-opens the E9 B1 deviation-D8 leak (a confident "
            "fastText zh on a query with no Han would answer a non-Chinese question in "
            "Chinese)."
        )
    unsupported = sorted(c for c in set(codes) if tier_of(c, cfg=cfg) is not Tier.SUPPORTED)
    if unsupported:
        raise ConfigError(
            f"[languages].query_detect_extra names code(s) whose tier is not SUPPORTED: "
            f"{unsupported}. Their script machinery is not ready (km.common.lang.SCRIPT_READY) "
            "or no table places their script, so detection cannot be trusted and no composer "
            "instruction or abstain template exists for them."
        )
    return codes


def smoothing_max_distance(cfg: dict | None = None) -> int:
    """Paragraphs each side, for langdetect's smoothing pass (spec §A2.2 — the ruling's
    'nearest confident within 2')."""
    return int(
        _languages_section(cfg).get("smoothing_max_distance", DEFAULT_SMOOTHING_MAX_DISTANCE)
    )


def smoothing_min_letters(cfg: dict | None = None) -> int:
    """Below this many letters a paragraph is STRUCTURAL: it has no script signal of its own and
    may inherit any neighbour's label (spec §A2.2)."""
    return int(_languages_section(cfg).get("smoothing_min_letters", DEFAULT_SMOOTHING_MIN_LETTERS))


#: Scripts whose KNOWN languages are written WITH whitespace word breaks — derived, never
#: hand-listed, so a registry change carries into OI-263's clause 3 automatically.
_WHITESPACE_SCRIPTS: frozenset[Script] = frozenset(
    spec.script for spec in KNOWN.values() if spec.whitespace_words
)


def script_of(ch: str) -> Script:
    """Script of ONE character; anything that is not a letter is ``OTHER``."""
    if not ch.isalpha():
        return Script.OTHER
    cp = ord(ch)
    for script, ranges in SCRIPT_RANGES.items():
        if any(lo <= cp <= hi for lo, hi in ranges):
            return script
    return Script.OTHER


def script_shares(text: str) -> dict[Script, float]:
    """Share of each script among the LETTER characters of ``text`` (digits, punctuation,
    CJK punctuation and joiners never count). ``{}`` when there are no letters."""
    counts: dict[Script, int] = {}
    total = 0
    for ch in text:
        if ch.isalpha():
            s = script_of(ch)
            counts[s] = counts.get(s, 0) + 1
            total += 1
    return {s: n / total for s, n in counts.items()} if total else {}


def script_unit_shares(text: str) -> dict[Script, float]:
    """Like :func:`script_shares` but weighted by WORD UNITS: a whitespace-delimited script
    weighs ONE unit per TOKEN it appears in, a Han run of *n* characters weighs
    ``ceil(n / chars_per_word)``. Character shares understate Han ~2.5× (a Han character is
    most of a word); Task 2's laundering rule needs the unit-weighted view. ``{}`` when there
    are no letters.

    One unit per token — NOT per letter RUN — is the point: ``"e-mail ISO-9001 A-1024"`` is
    three words, not six, and per-run counting would inflate the Latin mass of hyphen- and
    digit-heavy technical text (dampening rules 4b/4c in the fail-OPEN direction). ``word_units``
    is token-exact for the same reason, so the two helpers agree on whitespace-script text.
    """
    cpw = {sp.script: sp.chars_per_word for sp in KNOWN.values() if not sp.whitespace_words}
    weights: dict[Script, float] = {}
    for token in text.split():
        token_scripts: set[Script] = set()
        run_script: Script | None = None
        run_len = 0
        for ch in token + "\0":
            sc = script_of(ch) if ch != "\0" else Script.OTHER
            if sc is run_script and sc is not Script.OTHER:
                run_len += 1
                continue
            if run_script in cpw and run_len and run_script is not None:
                weights[run_script] = weights.get(run_script, 0.0) + math.ceil(
                    run_len / cpw[run_script]
                )
            run_script, run_len = (sc, 1) if sc is not Script.OTHER else (None, 0)
            if sc is not Script.OTHER and sc not in cpw:
                token_scripts.add(sc)
        for sc in token_scripts:
            weights[sc] = weights.get(sc, 0.0) + 1.0
    total = sum(weights.values())
    return {sc: w / total for sc, w in weights.items()} if total else {}


def dominant_script(text: str) -> tuple[Script, float]:
    shares = script_shares(text)
    if not shares:
        return Script.OTHER, 0.0
    best = max(shares, key=lambda s: (shares[s], s.value))
    return best, shares[best]


def has_letters(text: str) -> bool:
    return any(ch.isalpha() for ch in text)


#: OI-263's fail-safe floor. PRE-REGISTERED at 8 (the registry row's own "~8"), NOT chosen
#: from the curve — the curve is a REPORT (W8-3 lane Z §7.2,
#: ``eval/reports/session-94/w8-3/lane-Z/probes/p6_oi263_curve.txt``).
UNSPACED_OTHER_MIN_LETTERS = 8


def unspaced_other_floor(sentence: str, n: int = UNSPACED_OTHER_MIN_LETTERS) -> bool:
    """OI-263 — the FAIL-SAFE floor for unspaced ``Script.OTHER`` sentences.

    True means: this sentence may NOT be exempted by a word-unit floor, and IS assertive.

    :func:`word_units` expands character runs only for KNOWN ``whitespace_words=False``
    scripts — today Han alone — so a Thai, kana-only Japanese or Khmer sentence whitespace-
    splits to ONE unit, slides under both readers' floors and is silently uncited. That is
    the D4 §1.8 fail-OPEN this closes.

    The predicate is defined on the sentence's LETTERS, deliberately independent of either
    reader's tokenisation (one counts word units over a citation-stripped string, the other
    first drops alphanumeric-free tokens), so the two readers cannot drift apart on it. ALL
    of:

    1. at least ``n`` LETTERS, a letter being ``str.isalpha`` — the same definition the share
       functions use, so digits, punctuation and joiners never count;
    2. EVERY letter maps to :data:`Script.OTHER`. One KNOWN-script letter — a kanji beside
       kana, a Latin unit symbol — takes the sentence out of the class and the readers'
       existing floors apply unchanged. ⚠ MEASURED (W8-3 lane Z, P2/P6): a "kana-only"
       sentence carrying KANJI is NOT in this class, because Han is KNOWN and its runs
       expand;
    3. no whitespace-delimited token carries a letter of a whitespace-words script (the
       registry row's own clause; implied by 2, stated because it was pre-registered).

    **RU/EN cannot move at any n, by construction**: a RU/EN sentence carries a
    whitespace-script letter and fails clause 2. A curve showing RU/EN movement would be a
    bug in this predicate, not a floor question.

    It is evaluated on the sentence AFTER each reader's own citation strip — a citation
    marker carries Latin letters and would otherwise take a Thai sentence out of the class —
    and BEFORE either reader's token count.
    """
    letters = [ch for ch in sentence if ch.isalpha()]
    if len(letters) < n:
        return False
    if any(script_of(ch) is not Script.OTHER for ch in letters):
        return False
    return not any(
        script_of(ch) in _WHITESPACE_SCRIPTS
        for tok in sentence.split()
        for ch in tok
        if ch.isalpha()
    )


def word_units(text: str, cfg: dict | None = None) -> int:
    """Whitespace tokens, where a run of *n* characters of a ``whitespace_words=False``
    script counts ``ceil(n / chars_per_word)`` units. On whitespace-script text this is
    exactly ``len(text.split())`` (identity pin)."""
    del cfg  # reserved: chars_per_word is a KNOWN-spec property, not an activation property
    cpw = {s.script: s.chars_per_word for s in KNOWN.values() if not s.whitespace_words}
    units = 0
    for token in text.split():
        units += 1
        run_script: Script | None = None
        run_len = 0
        extra = 0
        for ch in token + "\0":
            s = script_of(ch) if ch != "\0" else Script.OTHER
            if s in cpw and s is run_script:
                run_len += 1
                continue
            if run_script is not None and run_len:
                extra += math.ceil(run_len / cpw[run_script]) - 1
            run_script, run_len = (s, 1) if s in cpw else (None, 0)
        units += extra
    return units


def language_for_script(
    script: Script, cfg: dict | None = None, *, active_set: frozenset[str] | None = None
) -> str | None:
    """The ACTIVE language that uniquely owns ``script`` (HAN→zh, ARABIC→fa once active).
    LATIN and CYRILLIC are shared by many languages → ``None`` (fastText decides).
    ``active_set`` lets a caller that already resolved the set (langdetect) pass it through
    instead of re-reading cfg per paragraph."""
    if script in _AMBIGUOUS_SCRIPTS:
        return None
    codes = active_set if active_set is not None else active(cfg)
    owners = [code for code in sorted(codes) if KNOWN[code].script is script]
    return owners[0] if len(owners) == 1 else None


def nospace_terminator_class(cfg: dict | None = None) -> str | None:
    """The regex character class (WITHOUT brackets) of every active language's terminators
    that need no following whitespace — e.g. ``"。！？；"`` once zh is active — or None.
    post_checks builds its opener-lookahead split rule from this; the chunker uses
    :func:`sentence_split_regex`. One source, so the two splitters cannot drift."""
    chars = "".join(
        KNOWN[c].sentence_terminators
        for c in sorted(active(cfg))
        if not KNOWN[c].terminator_needs_space
    )
    return re.escape(chars) if chars else None


def whitespace_terminator_class(cfg: dict | None = None) -> str:
    """The regex class BODY of every active language's needs-space terminators, first-seen
    order over the sorted active codes (Farsi DESIGN §2.1.6 (a): one source, the specs). GLOBAL,
    not per paragraph: with fa active an EN paragraph's ``؟ `` is a cut point too (T-F3 lists
    those). For en/ru/zh it is exactly the pinned ``.!?…``; with no whitespace-word language
    active it falls back to that pinned class, so the branch never vanishes."""
    out: list[str] = []
    for code in sorted(active(cfg)):
        sp = KNOWN[code]
        if not sp.terminator_needs_space:
            continue
        for ch in sp.sentence_terminators:
            if ch in _CLASS_METACHARS:
                raise ValueError(
                    f"language {code!r} terminator {ch!r} is a character-class metacharacter"
                )
            if ch not in out:
                out.append(ch)
    return "".join(out) or ".!?…"


def bidi_skip_class(cfg: dict | None = None) -> str | None:
    """:data:`BIDI_SKIP_CLASS` when any ACTIVE language is right-to-left, else None (the pinned
    pattern stays byte-identical with fa inactive)."""
    return BIDI_SKIP_CLASS if any(KNOWN[c].direction == "rtl" for c in active(cfg)) else None


def whitespace_split_branch(cfg: dict | None = None) -> str:
    """``(?<=[terminators])[bidi]*\\s+`` — the needs-space split branch, built from the specs.
    The bidi run is consumed with the whitespace, so it stays at the end of the sentence it
    follows once the chunker trims the span. en/ru/zh → exactly :data:`_WHITESPACE_BRANCH`."""
    skip = bidi_skip_class(cfg)
    tail = f"[{skip}]*" if skip else ""
    return f"(?<=[{whitespace_terminator_class(cfg)}]){tail}\\s+"


def sentence_split_regex(cfg: dict | None = None) -> re.Pattern[str]:
    """The whitespace branch (built from the active specs, :func:`whitespace_split_branch`),
    OR'd with ONE no-space branch over every active language's no-space terminators. Default
    active → exactly ``(?<=[.!?…])\\s+``."""
    ws = whitespace_split_branch(cfg)
    cls = nospace_terminator_class(cfg)
    return re.compile(ws if cls is None else f"{ws}|(?<=[{cls}])")


def legacy_encoding_candidates() -> tuple[str, ...]:
    """Every KNOWN language's legacy encodings, multi-byte first, then cp1252 as the
    Western fallback (the pre-registry tail). Order is the tie-break preference."""
    ordered: list[str] = []
    for s in KNOWN.values():
        for enc in s.legacy_encodings:
            if enc not in ordered:
                ordered.append(enc)
    multi = [e for e in ordered if e in _MULTIBYTE_ENCODINGS]
    single = [e for e in ordered if e not in _MULTIBYTE_ENCODINGS]
    return tuple(multi + single + ["cp1252"])


def is_multibyte_encoding(enc: str) -> bool:
    return enc.lower() in _MULTIBYTE_ENCODINGS
