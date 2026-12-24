"""Query language detection + normalization (Wave 3b Task 1, FR-R1).

Pinned contract (docs/plans/wave-3b-retrieval-answers.md, Fixed interfaces):

- ``normalize_query``: NFC-normalize, strip, collapse internal whitespace.
- ``detect_query_language`` -> 'ru' | 'en' | 'zh' | 'mixed' | 'und' (plus any code named by
  ``[languages].query_detect_extra`` — OI-394, see below):
  script heuristics FIRST (queries are short — script presence is far more reliable
  than a statistical model on a five-word query):
  * Han-dominant (>= half the LETTERS) -> 'zh', UNLESS the confident fastText label is
    `ja`/`ko` -> 'und' (E9 B1, review M-2: a kanji-heavy Japanese or hanja-bearing Korean
    query is Han-dominant by script and must not be laundered into Chinese);
  * Han at/above ``[languages].foreign_script_share`` of the WORD UNITS beside Latin or
    Cyrillic -> 'mixed' (E9 B1, pair-agnostic);
  * OI-496 (session 111, rule C as ruled by the controller): with >= 2 Cyrillic letters, 'ru' when
    Cyrillic covers >= 80 % of the letters that COUNT, where a Latin whitespace token that is
    all-caps, digit-bearing or Capitalised (a name / acronym / code shape) does not count — unless
    no Latin token counted at all and raw Latin letters outnumber Cyrillic (then the next two
    branches decide, as before). Russian syntax with lowercase Latin jargon and English questions
    with Cyrillic names are KNOWN RESIDUALS this letter-share rule cannot separate (they read as
    before);
  * both Latin and Cyrillic with >= 2 word chars each -> 'mixed';
  * OI-505 rule 2 (owner R-136-47, session 136): a 'mixed' result from ANY branch above becomes 'en' when the
    question carries >= 2 lowercase English function words and every Cyrillic word is Capitalised, all-caps or
    quoted (an English question naming Russian people or organisations). The Russian-syntax-with-lowercase-Latin
    residual above is untouched (rule 1 was not built);
  * Cyrillic only (no Latin) -> 'ru';
  otherwise fall through to fastText lid.176 via the km.ingest.langdetect model
  loader with a low-confidence floor (< 0.5 -> 'und'; labels outside {en, ru} ->
  'und' — the Wave-3a {en, ru} + confidence-floor mapping). Inputs with no
  letters at all (empty, emoji, digits/punctuation) are 'und' without a model call.

Farsi FA-1d.3 (session 141b, DESIGN §2.7): with ``fa`` in ``[languages].active`` an Arabic-script-dominant query
(>= half the letters) is ``'fa'`` on lid.176's confident ``fa``, or on a confident ``ar`` / unsure model plus the
§2.1.5 letter evidence; never ``'ar'``, never a relabel of a confident ``ur``/``ckb``/``ps``. With fa inactive the
branch does not exist and every value below is byte-identical.

E9 B1 (OI-264, D-IMPL-236) widened the contract from four values to the FIVE above. `zh` is
produced ONLY by the script branch — never by the fastText fall-through, whose fold stays keyed
on ``km.common.lang.first_class()`` (deviation D8 of the B1 plan: a confident fastText `zh` on a
query with no Han is incredible by construction, and the fold is what keeps `de`/`uk`/`ja` out of
the persisted rows). The fold keys on `first_class` and NOT on `active` for the same reason it
did before: `active` flips for a language before the retrieval plane can answer in it.

OI-394 / W8-1 (D-IMPL-278 decision 2) makes the fall-through fold CONFIGURABLE, and only the
fold: ``label if label in (first_class() | set(query_detect_extra())) else 'und'``. With
``[languages].query_detect_extra`` ABSENT the fold is exactly ``first_class()`` and every value
above is byte-identical; with ``= ["de", "es"]`` a confident German query returns the literal
``"de"`` so the composer can instruct in it, the abstain template can answer in it and
``answers.answer_language`` stops reading ``en``. The lever is NOT activation — it does not
touch ``[languages].active``, the FTS trigger, the claim plane or ``km.strata_gates``
(D-IMPL-235). The SCRIPT branches above are untouched by the lever: de/es are Latin, so a German+
Russian sentence is still ``mixed`` and a Han-dominant one still ``zh`` (a lone Capitalised German
noun inside a Russian question is name-shaped under OI-496 and reads ``ru``).

E8 note (spec §A2, supersedes the OI-43 note): langdetect no longer emits the placeholder
`foreign` — a confident paragraph gets its REAL ISO code (`de`, `uk`, `ja`, `zh`). Queries adopt
that only for `zh`, and only through the script branch above; every other confident label outside
`first_class()` still folds to 'und'. The composer's answer-language rule already treats every
non-first-class label identically ("answer in the language of the question").
"""

from __future__ import annotations

import re
import unicodedata

from km.common.lang import (
    Script,
    active,
    dominant_script,
    first_class,
    foreign_script_share,
    query_detect_extra,
    script_unit_shares,
)
from km.ingest.langdetect import (
    ARABIC_TAA_MARBUTA,
    FA_VETO_MIN_PERSIAN_LETTERS,
    NON_PERSIAN_ARABIC_SCRIPT_LETTERS,
    PERSIAN_NOT_ARABIC_LETTERS,
    PERSIAN_YEH_KEHEH,
)

#: fastText confidence floor — same value as langdetect's pinned paragraph rule.
MIN_CONFIDENCE = 0.5

# Cyrillic incl. supplement (Ukrainian/Belarusian letters share the block ranges).
_CYRILLIC_RE = re.compile(r"[Ѐ-ӿԀ-ԯ]")
_LATIN_RE = re.compile(r"[A-Za-z]")


#: Farsi DESIGN §2.7 + §2.1.5 (session 141b, FA-1d.3): the Arabic-script query branch's letter evidence.
#: FA-20 (session 142): the letter sets and the floor have ONE owner, ``km.ingest.langdetect`` (the paragraph veto
#: R5c reads the same values); the names below are this module's views of them, never second definitions.
#: Letters Arabic does not write (پ چ ژ گ). NOT a Persian test on their own: Urdu, Pashto and Sorani write them
#: too, which is why a CONFIDENT ur/ckb/ps/... label is never relabelled and why _NON_PERSIAN_LETTERS vetoes.
_PERSIAN_NOT_ARABIC = PERSIAN_NOT_ARABIC_LETTERS
#: Persian yeh / keheh (ی ک) — also Urdu/Pashto/Sorani letters; counted, with a floor.
_PERSIAN_YEH_KAF = PERSIAN_YEH_KEHEH
#: The query-side floor on ی/ک evidence when no letter of _PERSIAN_NOT_ARABIC is present: the paragraph veto's k
#: (one above TC-FA-1's known-worse planting ceiling, <= 2 per Arabic unit, DESIGN §4.1).
QUERY_FA_MIN_YEH_KAF = FA_VETO_MIN_PERSIAN_LETTERS
#: Arabic-only evidence: teh marbuta (ة). Its presence refuses the relabel (§2.1.5).
_TEH_MARBUTA = ARABIC_TAA_MARBUTA
#: Letters of OTHER Arabic-script languages that Persian orthography never uses (Urdu, Pashto, Sorani/Kurdish,
#: Sindhi). One of them refuses the relabel on an UNSURE model (split-over-merge: an unsure Urdu question must
#: not be answered in Persian).
_NON_PERSIAN_LETTERS = NON_PERSIAN_ARABIC_SCRIPT_LETTERS
#: The labels the branch reads as "the model is unsure or names an Arabic-script language Persian can be mistaken
#: for": a CONFIDENT label outside these is the model naming another language, and it folds as before.
_FA_RELABELABLE = frozenset({"ar", "und"})


def _persian_evidence(q: str) -> bool:
    """The §2.1.5 letter test on a query: Persian letter evidence and no Arabic-only / other-language evidence."""
    if _TEH_MARBUTA in q or any(ch in _NON_PERSIAN_LETTERS for ch in q):
        return False
    if any(ch in _PERSIAN_NOT_ARABIC for ch in q):
        return True
    return sum(ch in _PERSIAN_YEH_KAF for ch in q) >= QUERY_FA_MIN_YEH_KAF


#: OI-496: the share of COUNTED letters a script must cover to name the language (RD A.4).
_NAMING_SHARE = 0.8

#: OI-505 rule 2: an all-lowercase ASCII Latin word, and the edge punctuation stripped before testing a token.
_LOWER_LATIN_WORD_RE = re.compile(r"^[a-z]+$")
_EDGE_PUNCT_RE = re.compile(r"^[^\w]+|[^\w]+$")

#: OI-505 rule 2: the CLOSED English function-word list of the registered candidate (sha256 of the sorted,
#: space-joined words is pinned by tests/unit/retrieval/test_qlang_oi505_rule2.py).
_EN_FUNCTION = frozenset(
    "a an the is are was were be been being do does did if of to in on at by for from with without before after "
    "only not no and or but than then when while into onto over under this that these those it its as so can could "
    "should would will may must has have had which what who how why where all any every each".split()
)


def _counted_latin_letters(q: str) -> int:
    """Latin letters of the whitespace tokens that are NOT name-shaped.

    Name-shaped = all-caps (``AES``, ``IBM``), digit-bearing (``SGT-800``, ``30XA``) or Capitalised
    (``Stretch``, ``PostgreSQL``, ``ShiftRows``). Only all-lowercase Latin words (``pressure``, ``the``)
    count against Cyrillic — they are content, a name is a label.
    """
    n = 0
    for tok in q.split():
        letters = _LATIN_RE.findall(tok)
        if not letters:
            continue
        if any(ch.isdigit() for ch in tok) or letters[0].isupper():
            continue  # digit-bearing, Capitalised — and every all-caps token starts upper-case
        n += len(letters)
    return n


def normalize_query(query: str) -> str:
    """NFC-normalize, strip, and collapse all internal whitespace runs to one space."""
    return " ".join(unicodedata.normalize("NFC", query).split())


def detect_query_language(query: str) -> str:
    """Query language per the pinned heuristic-then-fastText rule (module docstring).

    Rule C (:func:`_rule_c`), then OI-505 rule 2 (:func:`_rule2_en_with_cyrillic_names`) on a 'mixed' result.
    """
    return _rule2_en_with_cyrillic_names(query, _rule_c(query))


def _rule2_en_with_cyrillic_names(query: str, base: str) -> str:
    """OI-505 rule 2 (owner R-136-47; registered candidate ``proto_en_cyr``, read GO at tag s136-pin-oi505-v2-prereg).

    When rule C says 'mixed', the question is 'en' if it carries >= 2 lowercase English function words
    (:data:`_EN_FUNCTION`) and every Cyrillic word is Capitalised, all-caps or inside a quotation. Built exactly as
    read — the registered function source (eval/reports/session-136/lanes/g4a5/probes/qlang_verdict.py
    ``arm_proto_en_cyr``) is pinned equal to this on the v1 + v2 read population by
    tests/unit/retrieval/test_qlang_oi505_rule2.py. A sentence-initial capitalised word ("Did", "Who") does not count
    as a function word; changing that would be a new candidate needing its own read (R-135-2 P3). No lever (the OI-496
    precedent).
    """
    nq = normalize_query(query)
    if base != "mixed":
        return base
    lw = _lower_latin_tokens(nq)
    if sum(w in _EN_FUNCTION for w in lw) < 2:
        return base
    in_quote = False
    for t in nq.split():
        opens = t[:1] in "«\"'“„"
        if opens:
            in_quote = True
        core = _EDGE_PUNCT_RE.sub("", t)
        if _CYRILLIC_RE.search(core) and not in_quote and not core[:1].isupper():
            return base
        if t[-1:] in "»\"'”" or t.rstrip("?,.!:;")[-1:] in "»\"'”":
            in_quote = False
    return "en"


def _lower_latin_tokens(q: str) -> list[str]:
    """Whitespace tokens that are all-lowercase ASCII Latin words once edge punctuation is stripped (rule 2)."""
    toks = []
    for t in q.split():
        w = _EDGE_PUNCT_RE.sub("", t)
        if _LOWER_LATIN_WORD_RE.match(w):
            toks.append(w)
    return toks


def _rule_c(query: str) -> str:
    """Rule C: the pinned heuristic-then-fastText rule before OI-505 rule 2 (module docstring)."""
    q = normalize_query(query)
    # E9 B1 (OI-264 closed for zh): the script branch, registry-decided, and BEFORE the Cyrillic
    # branches — a Cyrillic+Han query carries no Latin, so the `cyrillic > 0 and latin == 0`
    # branch below would otherwise read it as 'ru'. A Han-dominant query is 'zh'; Han present
    # alongside Latin/Cyrillic at or above [languages].foreign_script_share (unit weighted — the
    # langdetect R5 key, because character shares understate Han ~2.5x) is 'mixed', pair-agnostic
    # (R-5). Below that share the query is whatever fastText says of its dominant script.
    # ONE model call at most, shared by the Han branch and the fall-through (review M-2).
    predicted: tuple[str, float] | None = None

    def predict() -> tuple[str, float]:
        nonlocal predicted
        if predicted is None:
            # Deliberate reuse of langdetect's internal label rule: identical lid.176 singleton
            # (no second model load). foreign_min_chars=0: langdetect's 30-char bar is tuned for
            # document paragraphs (junk one-char "paragraphs" must not vote foreign) and is
            # meaningless for a short query.
            from km.ingest.langdetect import _predict_label

            predicted = _predict_label(q, MIN_CONFIDENCE, foreign_min_chars=0)
        return predicted

    script, share = dominant_script(q)
    if script is Script.HAN and share >= 0.5:
        # BL-1 on the query side (review M-2): a kanji-heavy Japanese query — and a hanja-bearing
        # Korean one — is Han-DOMINANT by character share, and returning `zh` on the script alone
        # would set answers.answer_language='zh' and answer a Japanese question in Chinese. The
        # model's CONFIDENT raw `ja`/`ko` is the same door the paragraph rule halts on; it folds
        # to 'und' (answer in the language of the question), never to `zh`.
        raw, _conf = predict()
        return "und" if raw in ("ja", "ko") else "zh"
    if script is Script.ARABIC and share >= 0.5 and "fa" in active():
        # Farsi DESIGN §2.7 (session 141b, FA-1d.3), mirroring the Han branch and INERT while fa is not in
        # [languages].active (the production identity until FA-9). lid.176's confident `fa` names fa; a confident
        # `ar` — or an unsure model — names fa only on the §2.1.5 letter evidence; a confident ur/ckb/ps/... label
        # is NEVER relabelled (ی/ک are their letters too). `ar` is never produced: it is not in the fold, so a real
        # Arabic question stays 'und' (answer in the language of the question), exactly as today.
        raw, _conf = predict()
        if raw == "fa" or (raw in _FA_RELABELABLE and _persian_evidence(q)):
            return "fa"
        return raw if raw in (first_class() | set(query_detect_extra())) else "und"
    unit = script_unit_shares(q)
    if unit.get(Script.HAN, 0.0) >= foreign_script_share() and (
        unit.get(Script.LATIN, 0.0) > 0.0 or unit.get(Script.CYRILLIC, 0.0) > 0.0
    ):
        return "mixed"
    cyrillic = len(_CYRILLIC_RE.findall(q))
    latin = len(_LATIN_RE.findall(q))
    if cyrillic >= 2 and latin > 0:
        # OI-496: acronyms, codes and names inside a Russian question must not make it 'mixed'.
        counted = _counted_latin_letters(q)
        if cyrillic / (cyrillic + counted) >= _NAMING_SHARE and not (
            counted == 0 and latin > cyrillic
        ):
            return "ru"
    if cyrillic >= 2 and latin >= 2:
        return "mixed"
    if cyrillic > 0 and latin == 0:
        return "ru"
    if not any(ch.isalpha() for ch in q):
        return "und"
    # Deliberate reuse of langdetect's internal label rule: identical {en, ru} +
    # confidence-floor mapping. EVERY confident non-first-class label folds to 'und' below,
    # regardless of length (module docstring, OI-43 note).
    label, _conf = predict()
    # The pinned contract is {'ru','en','zh','mixed','und'} UNION [languages].query_detect_extra
    # (module docstring; types.py, trace.py, ask.py all assume it), and `zh` is reachable ONLY
    # through the Han script branch above, so every confident label from the model outside the
    # fold still goes to 'und' — which is exactly what the old `== "foreign"` fold did, now
    # expressed through the registry instead of through a label that no longer exists. The fold
    # is still NOT `active()` (E9 B1 deviation D8): a fastText `zh` on a query with no Han at all
    # is incredible by construction, and `active` flips for a language before the retrieval plane
    # can answer in it. OI-394 widens it by an EXPLICIT, query-side-only lever instead, so a code
    # can be named here without any of `active`'s corpus-side consequences.
    return label if label in (first_class() | set(query_detect_extra())) else "und"
