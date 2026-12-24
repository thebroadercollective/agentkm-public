"""Deterministic name-shape lint for attribute mints (session-39 Package 1, contract §2 M-3).

Once ``resolution.attribute_born_canonical`` is ON, a lint-PASSING mint becomes canonical
vocabulary with no human in the loop: it groups contradictions, it fills KNOWN_ATTRIBUTES,
it names pages. This module is the screen that decides which mints get that and which divert
to the old ``status='proposed'`` + ``attribute_proposal`` lane.

**What this is NOT.** It is not a quality judgement and not a semantic check — no model, no
DB, no config, no network. It answers exactly one question: *is this string SHAPED like a
predicate name?* A sentence fragment, a homoglyph-corrupted token, a bare number or a
control character is a defect of shape and is detectable deterministically; "is
`boiling point` a useful predicate here?" is not, and is left to the collision probe, the
OI-130 merge lane, the tension suppress-attribute route and ``km attributes suppress``.

**FAIL semantics (settled in the contract).** Any flag → the mint is diverted to
``status='proposed'`` and files the review item exactly as today, with the flags carried in
``ref["lint_flags"]`` so the reviewer sees WHY. The lint NEVER blocks a mint, NEVER edits a
name, and never changes which ``attribute_id`` a claim binds to.

**Why the caps are MODULE CONSTANTS and not config** (precedent: ``scope_vote.NEG_TOKENS``):
they are measured artifacts of a calibration run over the real registry, not operational
levers. An admin PUT or a quiet km.toml edit must not be able to move the boundary between
"canonical without review" and "queued for a human" — that boundary moves only with a
re-measurement and a commit.

CALIBRATION PROVENANCE: ``eval/tools/attribute_lint_calibration.py`` streams every
``km.attributes.canonical_name`` through this module and writes
``eval/reports/session-39/attribute-lint-calibration.md`` (fail rate per rule per status
stratum + examples). The pre-registered acceptance band is in the Package 1 plan §3.1:
canonical-stratum fail rate ∈ [0.1%, 2.0%], suppressed-stratum fail rate ≥ canonical.
⚠ The constants below are the plan's INITIAL values; the calibration run is the gate that
either ratifies them or replaces them (and this docstring records which, with the report's
measured numbers, when it does).
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from km.common.fa_fold import ARABIC_LETTER, ZWNJ

__all__ = [
    "MAX_CHARS",
    "MAX_WORDS",
    "QUOTE_PAIRS",
    "TERMINAL_PUNCTUATION",
    "LintResult",
    "has_joining_letter",
    "lint_attribute_name",
    "property_name",
]

#: Whitespace-separated token ceiling. Above this the string reads as a sentence fragment
#: ("bas-relief on the Arizona elevator depicts …") rather than a predicate name. Initial
#: value; ratified or replaced by the calibration run (see module docstring).
MAX_WORDS = 8

#: Character (NOT byte) ceiling — Cyrillic is 2 bytes/char in UTF-8 and a byte cap would
#: silently halve the allowance for RU names.
MAX_CHARS = 96

#: Sentence-ending punctuation. ``.`` is deliberately IN the set even though it also ends RU
#: abbreviations ("макс. темп."): the cost of including it is a divert to human review, the
#: cost of excluding it is every truncated sentence fragment becoming canonical vocabulary.
TERMINAL_PUNCTUATION = frozenset(".,;:!?…")

#: Matched wrapping quotes an extractor sometimes leaves around the whole surface. Straight
#: quotes are their own partner; the typographic pairs are directional.
QUOTE_PAIRS: frozenset[tuple[str, str]] = frozenset(
    {
        ('"', '"'),
        ("'", "'"),
        ("«", "»"),
        ("“", "”"),  # “ ”
        ("‘", "’"),  # ‘ ’
    }
)

#: Cyrillic code blocks that a "mixed script" token may not combine with Latin letters.
_CYRILLIC_RANGES = ((0x0400, 0x04FF), (0x0500, 0x052F), (0x2DE0, 0x2DFF), (0xA640, 0xA69F))


@dataclass(frozen=True)
class LintResult:
    """``ok`` is exactly ``flags == ()`` — there is no "warning" severity by design."""

    ok: bool
    flags: tuple[str, ...]


def _is_cyrillic(ch: str) -> bool:
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _CYRILLIC_RANGES)


def _is_latin(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z")


_JOINERS = frozenset({ZWNJ, "\u200d"})


def _joining_script(ch: str) -> str | None:
    if ch in ARABIC_LETTER and ch.isalpha():
        return "ARABIC"
    if ch.isalpha():
        script = unicodedata.name(ch, "").partition(" ")[0]
        if script in {"SYRIAC", "MANDAIC", "NKO", "MONGOLIAN", "PHAGS-PA", "ADLAM"}:
            return script
    return None


def has_joining_letter(surface: str) -> bool:
    """Does ``surface`` hold a letter of a joining script (a name the half-space can stand in)?"""
    return any(_joining_script(ch) is not None for ch in surface)


def _is_control(surface: str, i: int) -> bool:
    ch = surface[i]
    if ch in _JOINERS and 0 < i < len(surface) - 1:
        script = _joining_script(surface[i - 1])
        if script and script == _joining_script(surface[i + 1]):
            return False
    return unicodedata.category(ch) in ("Cc", "Cf")


def property_name(surface: str) -> str:
    """D-IMPL-440: the solid spelling for lookup and mint only; never edit the claim's surface.

    As in fa_key, ignore the half-space. Do not apply the rest of that entity fold to properties,
    or let removal erase a lint failure (including an overlong or malformed spelling).
    """
    if _JOINERS.isdisjoint(surface) or not lint_attribute_name(surface, None).ok:
        return surface
    return "".join(ch for ch in surface if ch not in _JOINERS)


def lint_attribute_name(surface: str, value_type: str | None) -> LintResult:
    """Screen one attribute surface for name SHAPE defects.

    Args:
        surface: the extractor's attribute surface, exactly as it would be written to
            ``km.attributes.canonical_name`` (this function never normalizes it).
        value_type: the extractor's value-type guess. Accepted for interface stability and
            for future type-conditional rules; no current rule reads it, and that is
            deliberate — a wrong ``value_type`` is a content defect, not a shape defect,
            and is handled by the merge/suppress lanes.

    Returns:
        :class:`LintResult` with sorted, de-duplicated flags. Empty flags = ``ok``.
    """
    del value_type  # documented above: no shape rule is value-type conditional (yet)
    found: set[str] = set()

    if surface != surface.strip():
        found.add("unstripped")
    if len(surface) > MAX_CHARS:
        found.add("too_long")

    tokens = surface.split()
    if len(tokens) > MAX_WORDS:
        found.add("too_many_words")
    for token in tokens:
        if any(_is_latin(c) for c in token) and any(_is_cyrillic(c) for c in token):
            found.add("mixed_script_token")
            break

    stripped = surface.strip()
    if stripped and stripped[-1] in TERMINAL_PUNCTUATION:
        found.add("terminal_punctuation")
    if len(stripped) >= 2 and (stripped[0], stripped[-1]) in QUOTE_PAIRS:
        found.add("quote_wrapped")

    if any(_is_control(surface, i) for i in range(len(surface))):
        found.add("control_chars")
    # "No letter of EITHER script" — a value leaked into the name slot ("12.5", "1 000 000").
    # ``str.isalpha`` is Unicode-wide on purpose: a Greek or CJK name is not a numeric name.
    if not any(c.isalpha() for c in surface):
        found.add("numeric_name")

    return LintResult(ok=not found, flags=tuple(sorted(found)))
