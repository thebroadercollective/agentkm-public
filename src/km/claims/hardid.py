"""Hard-identifier harvesting for entity resolution (Task 4).

Deterministic regex extraction of the identifier kinds that give an *exact* entity match
(`hard_id_match`) — GOST/ISO/IEEE standard numbers, part/designator numbers, and contract
line references. Captured ids are normalized identically to the way the mint path stores
`entities.identifiers` (collapse inner whitespace → single space, en-dash → hyphen,
upper-case) — otherwise the `@>` containment probe could never match (blocking.py).

Storage/probe shape is pinned as ``{kind: [values]}`` (Fixed interfaces): the returned dict
only carries kinds that actually matched, values de-duplicated and sorted for determinism.

**What binds (OI-1399).** A standard's number names the STANDARD, not the thing it follows: "Gate valve ISO 9001" and
"Ball valve ISO 9001" are two things. So code joins two names by a number only where EACH IS that number and nothing
else (:func:`own_number`); a number inside a longer name, or met only in the passage, proposes the pair to the link model
(``km.graph.subjects.identity``) and never binds.

**Eligibility (session-16b, hard-id over-collapse fix).** Harvesting and STORING an identifier says nothing of that. Only
:data:`HARD_BINDING_KINDS` found in the SURFACE speak for a name (:func:`harvest_binding_identifiers`: the link stage's
rules, and what is proposed). Everything else — ``part_no`` (whose regex
matches ordinary domain vocabulary: ``COVID-19``, ``SHA-1``, ``AES-128``),
``contract_line``, and every free-text kind the extractor invents (``rfc``, ``isbn``, ``doi``,
``year``, ``composer``, ...) — stays queryable METADATA on ``entities.identifiers`` and never
takes the guard-free arm-1 shortcut.
"""

from __future__ import annotations

import re
import unicodedata
from typing import NamedTuple

#: The ONLY identifier kinds allowed to hard-bind an entity (Design §5.2's "strongest arm"
#: narrowed to the kinds that actually earn it). These three are keyword-anchored AND
#: globally unique by construction — a GOST/ISO/IEEE number names exactly one standard.
#:
#: ``contract_line`` is keyword-anchored too but is deliberately EXCLUDED BY NAME: it is
#: inherently non-unique ("clause 5.1" recurs in every contract), so containment says nothing
#: about identity. ``part_no`` and the extractor's free-text kinds are excluded because they
#: are unvalidated — live ``rfc`` values are bare citation numbers, and ``part_no`` was the
#: mechanism behind 100% of the ≥7-surface entity over-collapse (mNexspike, 262 surfaces).
HARD_BINDING_KINDS: frozenset[str] = frozenset({"gost", "iso", "ieee"})

# Pinned patterns (Task 4). IGNORECASE where the prefix is a fixed keyword; part_no stays
# case-sensitive because designators are upper-case letters + digits.
_PATTERNS: dict[str, re.Pattern[str]] = {
    # Suffix dashes accept BOTH ASCII hyphen and en-dash ([-–]) so Russian-typeset
    # standards ("ГОСТ 12.1.005–88") capture the year suffix; normalize_identifier then
    # folds the en-dash to a hyphen (T4-DA-3 reconciliation — the pinned "en-dash → hyphen"
    # normalization was previously dead for these kinds because the regex captured only '-').
    # OI-284: the dash class also accepts the em-dash ([-–—]), with an optional single
    # whitespace between the dash and the year (OCR sometimes typesets "— 2015"). Two
    # surfaces of the SAME edition (em-dash-space vs. ASCII hyphen) must harvest the same
    # normalized token; `normalize_identifier` below folds the dash + that whitespace so
    # they do. Two DIFFERENT editions must still stay distinct — this only widens what
    # counts as the separator, never what digits follow it.
    #
    # Round-1 fold (M1/M2): the optional whitespace is deliberately narrow, for two
    # independent reasons:
    #   (M1) it is allowed ONLY immediately before a 4-digit, year-shaped tail — never
    #        before a bare 2-3 digit number and never inside a repeated part-number group
    #        (`ISO 9001-3-7`). Without this, "ISO 9001— 3 samples" (an ordinary Russian
    #        sentence dash before an unrelated count) harvested the fabricated part id
    #        `ISO 9001-3`, and "ГОСТ 12345— 10 шт" harvested a fabricated 2-digit edition
    #        `ГОСТ 12345-10` — both cross-entity false-bind regressions (invariant 4).
    #   (M2) it is allowed ONLY after a TYPOGRAPHIC dash ([–—]), never after a bare ASCII
    #        hyphen (`-`). `normalize_identifier` folds whitespace only around [–—] (a bare
    #        ASCII hyphen is pinned to never carry it — see its docstring), so a hyphen +
    #        space surface ("IEEE 802.11- 2016") must NOT be captured with the space inside
    #        the match: it would fullmatch the pattern, keep the embedded space untouched by
    #        normalize_identifier, and mint a token that differs from the unspaced
    #        `IEEE 802.11-2016` — splitting one edition into two binding ids. Such a
    #        malformed spaced-ASCII surface simply harvests WITHOUT its year suffix.
    #
    # Round-2 fold (M1′): round-1's `\s?\d{4}` in the SPACED alternative was 4-digit-shaped,
    # not YEAR-shaped — it still let a sentence dash before an ordinary 4-digit count or price
    # fabricate an edition ("ГОСТ 12345— 5000 руб" → `ГОСТ 12345-5000`, "ISO 9001— 2000 items"
    # → `ISO 9001-2000`), a bind-eligible false edition (invariant 4). The SPACED alternative
    # only is now `\s?(?:1[89]|20)\d{2}` — bounded to [1800, 2099] like `decide._YEAR_RE` and
    # the census `_YEAR_RE`. The TIGHT (no-space) alternative (`\d{2,4}`, used for "-88" 2-digit
    # GOST editions and unspaced 4-digit years alike) is UNCHANGED by this fold.
    "gost": re.compile(
        r"\bГОСТ\s?Р?\s?\d+(?:\.\d+)*(?:-\d{2,4}|[–—](?:\d{2,4}|\s?(?:1[89]|20)\d{2}))?\b",
        re.IGNORECASE | re.UNICODE,
    ),
    "iso": re.compile(
        r"\bISO(?:/IEC)?\s?\d+(?:[-–—]\d+)*(?:-\d{4}|[–—]\s?(?:1[89]|20)\d{2})?(?::\d{4})?\b",
        re.IGNORECASE | re.UNICODE,
    ),
    "ieee": re.compile(
        r"\bIEEE\s?(?:Std\s?)?\d+(?:\.\d+)*(?:-\d{4}|[–—]\s?(?:1[89]|20)\d{2})?\b",
        re.IGNORECASE | re.UNICODE,
    ),
    # A designator must carry at least one DIGIT (lookahead): without it the pattern read
    # ordinary hyphenated capitals as part numbers — "IV–VI" (a Roman-numeral intensity
    # range, cert-1 FM #6) and "TIME-WAIT". Real designators (ACM-R5, ЗД-25, KV-880,
    # COVID-19, MIG-29) all keep matching.
    #
    # The lookahead MIRRORS the body's token structure instead of scanning a looser
    # character class: the old `[A-ZА-Я0-9-–]*\d` ran past what the body could consume,
    # so "AB-CD--7" satisfied the digit test with a "7" the body never reaches and
    # harvested the digit-less part_no "AB-CD" (final-review finding). Requiring the digit
    # to sit at the end of a body-shaped prefix keeps it inside the eventual match.
    "part_no": re.compile(
        r"\b(?=[A-ZА-Я]{2,}(?:[-–][A-ZА-Я0-9]+)*[-–]?\d)"
        r"[A-ZА-Я]{2,}[-–][A-ZА-Я0-9]{1,}(?:[-–][A-ZА-Я0-9]+)*\b",
        re.UNICODE,
    ),
    "contract_line": re.compile(
        r"\b(?:п\.|пункт|clause|line item)\s?\d+(?:\.\d+)*\b", re.IGNORECASE | re.UNICODE
    ),
}


#: Kinds harvested from the SURFACE only, never from the evidence quote (D-IMPL-197 (a)(1)).
#: Both are unanchored/non-unique, so an occurrence in a quote is evidence about the quote,
#: not about the identity of the surface (cert-1 FM #7).
SURFACE_ONLY_KINDS: frozenset[str] = frozenset({"part_no", "contract_line"})


def normalize_identifier(raw: str) -> str:
    """Collapse inner whitespace, fold en-/em-dash to hyphen, upper-case (pinned order).

    OI-284: an em-dash edition separator ("34.12— 2015") and an ASCII-hyphen one
    ("34.12-2015") must normalize to the IDENTICAL token when they name the same edition —
    that is what lets two surfaces of one edition bind to one id. `\\s*[–—]\\s*` folds both
    the dash character AND any whitespace immediately around it (the OCR space before the
    year); a bare ASCII hyphen is left alone since none of `_PATTERNS` captures whitespace
    around one (round-1 fold M2 — the patterns themselves now refuse an ASCII-hyphen-plus-
    space surface rather than harvest it with the space embedded, so this invariant holds
    for every value this module produces).

    Round-1 fold (m4): this function is also called directly on free-text
    extractor-supplied identifier VALUES that never went through `_PATTERNS` —
    `resolve.py`'s merge (any kind) and `decide.py`'s `part_no` re-normalization. Those
    inputs are not regex-shaped, so an extractor value containing a literal
    "<number>- <number>" (ASCII hyphen + space) folds to nothing here and is stored with
    the space intact — a re-keying identity lever on re-resolve, not a fresh-mint one
    (metadata only: `filter_binding_identifiers` still requires a `fullmatch` against
    `_PATTERNS`, so this can never change what binds).

    Round-2 fold (m4′): the SAME free-text path re-keys the other direction too. The
    base normalization (a plain en-dash → hyphen character swap) kept whitespace around the
    dash, so `"ЗД – 25"` (spaced en-dash) normalized to `"ЗД - 25"`. This fix's
    `\\s*[–—]\\s*` folds that whitespace along with the dash, so the SAME free-text value now
    normalizes to `"ЗД-25"` instead — a re-key of any metadata identifier already minted from
    this exact spaced-en-dash shape under the old code (still metadata only: an ASCII hyphen
    with spaces, e.g. `"ЗД - 25"`, is a DIFFERENT input and is deliberately left unfolded —
    `_PATTERNS` never emits an ASCII-hyphen-plus-space token, so there is nothing for it to
    match against).
    """
    collapsed = re.sub(r"\s+", " ", raw).strip()
    hyphenated = re.sub(r"\s*[–—]\s*", "-", collapsed)  # en-/em-dash (+ its whitespace) → hyphen
    return hyphenated.upper()


def harvest_identifiers(surface: str, quote: str) -> dict[str, list[str]]:
    """Extract normalized hard identifiers from an entity surface and its evidence quote.

    ``gost``/``iso``/``ieee`` are searched in the surface AND the quote — those are
    keyword-anchored and globally unique, so a standard number cited anywhere in the evidence
    is a legitimate (metadata) fact about the claim. :data:`SURFACE_ONLY_KINDS` — ``part_no``
    and ``contract_line`` — are searched in the SURFACE only: they are unanchored and
    non-unique, and cert-1 FM #7 was exactly a quote-sourced designator ("робот ACM-R5")
    stamped onto a descriptive-phrase entity that never carried it.

    Returns ``{kind: [values]}`` for the kinds that matched, values normalized,
    de-duplicated and sorted (shape unchanged).
    """
    both = f"{surface}\n{quote}"
    out: dict[str, list[str]] = {}
    for kind, pattern in _PATTERNS.items():
        text = surface if kind in SURFACE_ONLY_KINDS else both
        values = {normalize_identifier(m.group(0)) for m in pattern.finditer(text)}
        if values:
            out[kind] = sorted(values)
    return out


def filter_binding_identifiers(identifiers: dict[str, list[str]]) -> dict[str, list[str]]:
    """Reduce a harvested/stored ``{kind: [values]}`` map to the subset that may speak for a name (what the link stage's
    rules read and what is proposed to the model; what BINDS is :func:`own_number`).

    Two independent conditions, both required (session-16b review M1):

    * the kind is in :data:`HARD_BINDING_KINDS`;
    * the value ``fullmatch``es that kind's own pattern. This matters for the extractor's
      own ``entities[].identifiers`` block (``resolve.py``'s merge), which is free-form model
      output: ``{"iso": "9001"}`` or ``{"gost": "see the standard"}`` must not become a
      binding token just because the model chose an allowlisted key.

    Kinds/values that fail either condition are dropped from the PROBE set only — the caller
    still stores the full harvest as entity metadata.
    """
    out: dict[str, list[str]] = {}
    for kind in sorted(identifiers):
        if kind not in HARD_BINDING_KINDS:
            continue
        pattern = _PATTERNS.get(kind)
        if pattern is None:  # pragma: no cover - HARD_BINDING_KINDS ⊂ _PATTERNS by construction
            continue
        values = sorted({v for v in identifiers[kind] if v and pattern.fullmatch(v)})
        if values:
            out[kind] = values
    return out


class OwnNumber(NamedTuple):
    """The number a name consists of: ``series`` is the body and its series ('gost', 'gost r', 'iso', 'iso/iec', 'ieee')."""

    kind: str
    series: str
    number: str

    def __str__(self) -> str:
        return f"{self.series} {self.number}".upper()


#: A folded name that is one standard's number: the body's name in either script, then the number with its parts, and its
#: edition. Nothing may stand before, between or behind.
_OWN_NUMBER = re.compile(
    r"(?:(?P<gost>гост|gost)(?P<r>\s?[рrp](?=[\s\d]))?"
    r"|(?P<iso>iso|исо|ایزو)(?P<iec>/(?:iec|мэк))?"
    r"|(?P<ieee>ieee)(?:\s?std\.?)?)"
    r"\s?(?P<number>\d+(?:\.\d+)*(?(ieee)[a-z]{0,3})(?:-\d+(?:\.\d+)*)*(?::(?:1[89]|20)\d{2})?)"
)


def own_number(name: str) -> OwnNumber | None:
    """The standard's number this name IS, or None where it says anything else too.

    Folded: what km.graph.contract.name_key folds (case, width, quotes, dashes, edges), the digits of every script, the
    spaces around a dash, colon, dot or slash and behind the body's name, ГОСТ / GOST, ИСО / ISO / ایزو, МЭК / IEC, and the
    mark before a four-digit year (ISO 9001:2015, ISO 9001-2015). NOT folded, so two numbers, for the link model to answer:
    an edition beside none or beside another (ГОСТ 9698-86, ГОСТ 9698; -86, -1986), a part beside its whole (15408-1,
    15408), another series (ГОСТ Р, ГОСТ; ISO/IEC, ISO), a national adoption (DIN ISO 9001)."""
    m = _OWN_NUMBER.fullmatch(_folded(name))
    return None if m is None else _number_of(m)


#: The same number standing anywhere in a name, not cut out of a longer word or number.
_NUMBER_WITHIN = re.compile(rf"(?<![a-zа-яё0-9]){_OWN_NUMBER.pattern}(?![a-zа-яё0-9])")


def numbers_within(name: str) -> frozenset[OwnNumber]:
    """Every standard's number that stands in this name, folded as :func:`own_number` folds it: what a pair is PROPOSED
    by, in either direction; it never binds."""
    found = (_number_of(m) for m in _NUMBER_WITHIN.finditer(_folded(name)))
    return frozenset(n for n in found if n is not None)


def _folded(name: str) -> str:
    from km.graph.contract.name_key import name_key

    digits = "".join(
        str(unicodedata.decimal(ch)) if ch.isdecimal() else ch for ch in name_key(name)
    )
    return re.sub(r"\s*([-:./])\s*", r"\1", digits)


def _number_of(m: re.Match[str]) -> OwnNumber | None:
    number = m["number"].replace(":", "-")
    if m["gost"]:
        return OwnNumber("gost", "gost r" if m["r"] else "gost", number)
    if m["iso"]:
        return OwnNumber("iso", "iso/iec" if m["iec"] else "iso", number)
    # "IEEE 2020" is as well a conference of that year: cannot tell
    return (
        None if re.fullmatch(r"19[89]\d|20[0-3]\d", number) else OwnNumber("ieee", "ieee", number)
    )


def harvest_binding_identifiers(surface: str) -> dict[str, list[str]]:
    """The bind-eligible harvest: SURFACE-scoped and allowlist-filtered.

    Scope is the second half of the over-collapse fix. ``harvest_identifiers`` reads
    ``surface + "\\n" + quote``, and resolve unions that harvest across every claim sharing a
    ``(surface, language)`` key in a document — so one incidental mention in one quote used to
    stamp its token onto unrelated surfaces. An identifier cited in a QUOTE is evidence about
    the quote, not about the identity of the surface, so it stays metadata-only.
    """
    return filter_binding_identifiers(harvest_identifiers(surface, ""))
