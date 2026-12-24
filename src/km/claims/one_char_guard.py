"""OI-457 — the ONE-CHARACTER-BIND guard (invariant 4: split over merge), PURE and DARK.

The measurement (session 131 lane C1L, pre-registered; registry row OI-457): of 852 frame pairs a trigram bind joined on a
one-character edit, 29 were upheld as DIFFERENT entities at stage 2 (verdict FAIL against the bar). Its post-run
re-examination split every frame pair by a deterministic edit SUB-CLASS (eval/reports/session-131/c1l/
p50_reexamine_upheld.py, the rule of record; ported here verbatim, first match wins, case-folded):

  cross_script          the names differ only where one has a CYRILLIC letter and the other a LATIN one
  successor_designator  split on spaces / hyphens, exactly one token differs and both tokens are a Roman numeral (i, v, x)
                        or a single letter (II vs III, S vs O)
  sigil                 one name is the other plus ONE leading or trailing non-alphanumeric character
  s_insertion           one name is the other plus one letter s
  separator_swap        one non-alphanumeric character or space substituted, inserted or deleted inside the name
  letter_other          everything else

and costed each class: :data:`C1L_FRAME_COUNTS` (frame pairs, upheld DIFFERENT, read SAME — the
p50_reexamine_upheld.out "SUBCLASS" lines). A guard on a class diverts that class's one-character binds to a provisional
mint + review (the pre-accept veto vocabulary) instead of auto-merging them: it prevents the upheld false merges and also
refuses the pairs read SAME (recall cost, never a false merge).

DARK BY DEFAULT: :func:`one_char_guard_reason` fires only for the classes configured; :func:`classes_from_config` reads
``[resolution].one_char_guard_classes`` and returns None when the key is absent. WHICH classes is the owner's call: km.toml
ships ``["arabic_script_end_letter"]`` (R-142-171, below); no C1L class is enabled, nor the en/ru end-letter class.
The call site is
``km.claims.decide.pre_accept_veto`` (the lane h-ruled handoff patch, applied in session 142, lane fa-name-guard).

GOVERNANCE: the key is km.toml-only — it is in ``km.common.config.ADMIN_EDITABLE_EXCLUDE`` (fold F3 of REVIEW-r1), so the
config seed never mirrors it into an admin-editable ``km.config`` row (the ON CONFLICT trap the exclusion list records for
OI-151, OI-604 and OI-131). km.toml plus a worker restart is the only path, both directions.

R-142-171 (owner, 2026-11-17; card Q17-4 option A; OI-957 + OI-457): ONE further class, NOT a C1L sub-class and so outside
:func:`subclass` (the rule of record stays byte-identical) and outside :data:`C1L_FRAME_COUNTS`:

  arabic_script_end_letter  one name is the other plus ONE added Arabic-script LETTER (``km.common.fa_fold.ARABIC_LETTER``:
                            category L* in the five Arabic blocks; tatweel is deleted by the folded view) at the
                            END of one of its words, any word of the name. The script test reads the ADDED letter only, so a Latin name plus one
                            Persian letter is in the class; by script, so Arabic, Urdu and others get it (untested on
                            real names). A start or inside letter, a substitution, a digit (not a letter: the designator
                            veto covers a glued digit) and two letters are OUTSIDE it. English / Russian are unchanged
                            by this class (S117-Q036's en/ru half was deferred to the Wave 10 opening on the owner's
                            signature; it is the next class).

OI-457 / Wave 10 charter 3.3 (the English/Russian end-of-word name guard, R-142-171's deferral, R-142-288): ONE further
class, the same shape for the deferred scripts, also NOT a C1L sub-class:

  latin_cyrillic_end_letter one name is the other plus ONE added LATIN or CYRILLIC letter (``str.isalpha`` and a Unicode
                            name that starts LATIN / CYRILLIC, accented letters included) at the END of one of its
                            words, read on the same :func:`class_view` with the same word-final rule. The script test
                            reads the ADDED letter only: a Persian name plus one Latin letter is in THIS class, a Latin
                            name plus one Persian letter stays in the Arabic-script class. A start or inside letter, a
                            substitution (the session-104 synthetic "Aurora / Aurona" shape), a digit, a non-letter,
                            two letters and a new one-letter word are OUTSIDE it. It overlaps the C1L sub-classes
                            s_insertion (an added final s), successor_designator (II / III) and letter_other; its cost on
                            the C1L frame is read by the s143-namegd lane's probe (counts only). DARK: km.toml does not
                            name it; enabling it is the owner's act (it moves resolver_version).
                            Casefold expansion: the view casefolds, so a raw SUBSTITUTION whose casefold adds a letter
                            reads as an added end letter and is IN the class (German "Strauß" vs "Straus" -> "strauss"
                            vs "straus"; the "ﬁ" ligature likewise): a narrow extra divert, split direction.

ARMS (both end-letter classes): the guard acts on the pre_accept_veto hook that decide() / decide_with_llm() call
(resolve and relate). Two bind arms BYPASS it: the hard-identifier arm (``km.claims.blocking``, which binds before
blocking/decide and never calls the hook) and ``km.claims.translit_bind`` (which calls the hook without
``one_char_classes``). Those binds stay audited (resolver.hard_id_bind / the translit audit rows) and reversible, but an
end-letter pair that also shares a hard identifier, or binds by transliteration, still binds with a class on.

RE-ENCOUNTER (both end-letter classes): beside the shared raw case-folded exemption, a surface whose class_view equals
the view of any candidate form is never diverted by an end-letter class (a known form met again with other
punctuation); the C1L classes keep only the raw exemption.

THE VIEW (D-230 F1, D-236, D-239): the class is read on :func:`class_view` of both names, which is pg_trgm's own word
model — NFC, tatweel and the Arabic Mn marks deleted (except the 24 PG_TRGM_BREAK_MARKS, which are breaks: D-242), ``F0_SUBST`` (Arabic yeh/kaf -> Persian), casefold, then EVERY run
of non-alphanumeric characters (spaces, ZWNJ, hyphen, bidi marks LRM/RLM/U+061C and bidi controls, zero-width characters,
punctuation) collapsed to ONE space and both ends trimmed. The class asks: is the longer view the shorter view plus
exactly one Arabic-script letter at the end of one of its words? So an added letter that carries its own mark, an added
letter in decomposed form (alef + U+0653 = U+0622 under NFC), an Arabic-yeh/kaf spelling plus one end letter, and an
added letter next to a bidi mark or any other separator (also with a separator swap, accepted in the split direction,
INV.04) are each in it; a tatweel, a mark alone or a separator-only difference is not.

A new one-letter WORD is OUTSIDE the class in both forms (controller rulings D-236, D-239): name + " ی", and a letter
inserted into a double space — each adds a letter AND a word break to the view, not "one extra letter at the end of a
word".

"End of a word" follows the mechanism the class closes: pg_trgm pads every WORD (a run of alphanumerics; a combining mark
stays inside its word), so a name with T distinct trigrams plus one letter at a word end keeps T-1 of them and gains 2,
similarity (T-1)/(T+2) >= 0.83 for every T >= 16 (PREREG-TC-FA-5 section 3). The added letter is word-final when the next
character that is not a combining mark is not alphanumeric (a space, ZWNJ, a hyphen, punctuation) or the end of the name.
Every deletion index is read, so a doubled final letter (ی + ی), which ``_one_char_insert`` reports at its first index,
is in the class. Enabled by km.toml ``[resolution].one_char_guard_classes = ["arabic_script_end_letter"]`` (km.toml-only:
``ADMIN_EDITABLE_EXCLUDE``); the key is part of the ``[resolution]`` section, so ``resolver_version`` moves with it.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from typing import Any, NamedTuple

from km.common.fa_fold import ARABIC_LETTER, ARABIC_MN, F0_SUBST

CONFIG_KEY = "resolution.one_char_guard_classes"
CLASSES: frozenset[str] = frozenset(
    {
        "cross_script",
        "successor_designator",
        "sigil",
        "s_insertion",
        "separator_swap",
        "letter_other",
        "arabic_script_end_letter",
        "latin_cyrillic_end_letter",
    }
)
#: R-142-171: the Arabic-script end-of-word letter class (module docstring). Not a C1L sub-class.
ARABIC_SCRIPT_END_LETTER = "arabic_script_end_letter"
#: OI-457 / Wave 10 charter 3.3: the English/Russian (Latin / Cyrillic) end-of-word letter class (module docstring).
#: Not a C1L sub-class.
LATIN_CYRILLIC_END_LETTER = "latin_cyrillic_end_letter"
#: The one letter definition every Farsi consumer reads (km.common.fa_fold), never a second copy.
ARABIC_SCRIPT_LETTERS: frozenset[str] = ARABIC_LETTER
#: (frame pairs, upheld DIFFERENT at stage 2, read SAME by the stage-1 majority) per class —
#: eval/reports/session-131/c1l/p50_reexamine_upheld.out, the "P50 SUBCLASS" lines (counts only).
C1L_FRAME_COUNTS: dict[str, tuple[int, int, int]] = {
    "cross_script": (73, 0, 65),
    "successor_designator": (7, 6, 1),
    "sigil": (85, 15, 66),
    "s_insertion": (264, 3, 261),
    "separator_swap": (376, 4, 368),
    "letter_other": (47, 1, 46),
}

_ROMAN = re.compile(r"^[ivx]+$")
_TOKEN_SPLIT = re.compile(r"[\s-]+")


class Reason(NamedTuple):
    reason: str
    form: str


def _script(ch: str) -> str:
    n = unicodedata.name(ch, "")
    if n.startswith("CYRILLIC"):
        return "cyrillic"
    return "latin" if n.startswith("LATIN") else "other"


def _one_char_insert(long: str, short: str) -> int | None:
    """The index at which ``long`` carries one extra character relative to ``short``, else None."""
    if len(long) != len(short) + 1:
        return None
    for i in range(len(long)):
        if long[:i] + long[i + 1 :] == short:
            return i
    return None


def _is_mark(ch: str) -> bool:
    return unicodedata.category(ch).startswith("M")


def _word_final(s: str, i: int) -> bool:
    """Is ``s[i]`` the last letter of its word: only combining marks follow it before a non-alphanumeric or the end."""
    j = i + 1
    while j < len(s) and _is_mark(s[j]):
        j += 1
    return j == len(s) or not s[j].isalnum()


#: D-242 M1: the 24 Arabic-block Mn marks pg_trgm SPLITS a word on (not alphanumeric under the database's ctype), listed
#: explicitly; class_view keeps them as WORD BREAKS. Pinned against the live database's split by
#: tests/integration/test_one_char_guard_class_view_pg_trgm.py, so a glibc / ctype change turns it red.
PG_TRGM_BREAK_MARKS: frozenset[str] = frozenset(
    chr(c)
    for c in (
        [0x0658, 0x06DF, 0x06E0, 0x06EA, 0x06EB, 0x06EC]
        + list(range(0x08CA, 0x08D4))
        + [0x08E0, 0x08E1]
        + list(range(0x08EA, 0x08F0))
    )
)
#: What :func:`class_view` deletes outright: tatweel and every OTHER Arabic Mn mark (as F0 / fa_key do; pg_trgm keeps
#: those inside the word). Every other non-alphanumeric character is a WORD BREAK, not a deletion (D-239, D-242).
_CLASS_VIEW_DELETE: frozenset[str] = frozenset({"\u0640"}) | (ARABIC_MN - PG_TRGM_BREAK_MARKS)


def class_view(s: str) -> str:
    """pg_trgm's own word model of a name, the view the R-142-171 class is read on (D-230 F1, D-236, D-239): NFC ->
    delete tatweel and Arabic Mn marks (not PG_TRGM_BREAK_MARKS: breaks) -> F0_SUBST (Arabic yeh/kaf -> Persian) -> casefold -> EVERY run of
    non-alphanumeric characters (spaces, ZWNJ, hyphen, bidi marks and controls, zero-width, punctuation) becomes ONE
    space -> both ends trimmed. Two names pg_trgm splits into the same words read the same here."""
    chars = [
        F0_SUBST.get(ch, ch)
        for ch in unicodedata.normalize("NFC", s or "")
        if ch not in _CLASS_VIEW_DELETE
    ]
    words: list[str] = []
    cur: list[str] = []
    for ch in "".join(chars).casefold():
        if ch.isalnum():
            cur.append(ch)
        elif cur:
            words.append("".join(cur))
            cur = []
    if cur:
        words.append("".join(cur))
    return " ".join(words)


def _is_end_letter(a: str, b: str, is_letter: Callable[[str], bool]) -> bool:
    """In :func:`class_view` (pg_trgm's word model), the longer name is the shorter plus exactly ONE character that
    ``is_letter`` accepts, at the end of one of its words (symmetric; every deletion index is read). A new one-letter
    WORD is never in it: it adds a letter AND a word break to the view (D-236, D-239)."""
    x, y = class_view(a), class_view(b)
    if not x or not y or len(x) == len(y):
        return False
    long, short = (x, y) if len(x) > len(y) else (y, x)
    if len(long) != len(short) + 1:
        return False
    return any(
        is_letter(long[i]) and long[:i] + long[i + 1 :] == short and _word_final(long, i)
        for i in range(len(long))
    )


def is_arabic_script_end_letter(a: str, b: str) -> bool:
    """R-142-171: in :func:`class_view` (pg_trgm's word model), the longer name is the shorter plus exactly ONE
    Arabic-script letter at the end of one of its words (symmetric). A new one-letter WORD is never in the class: it
    adds a letter AND a word break to the view (D-236, D-239)."""
    return _is_end_letter(a, b, ARABIC_SCRIPT_LETTERS.__contains__)


def _is_latin_or_cyrillic_letter(ch: str) -> bool:
    """A LETTER (``str.isalpha``) whose Unicode name is LATIN or CYRILLIC (accented letters included; digits, marks,
    punctuation and every other script excluded)."""
    return ch.isalpha() and _script(ch) in ("latin", "cyrillic")


def is_latin_cyrillic_end_letter(a: str, b: str) -> bool:
    """OI-457 / charter 3.3: the R-142-171 shape for the script it deferred — in :func:`class_view`, the longer name is
    the shorter plus exactly ONE Latin or Cyrillic letter at the end of one of its words (symmetric; the script test
    reads the ADDED letter only)."""
    return _is_end_letter(a, b, _is_latin_or_cyrillic_letter)


def is_one_char_edit(a: str, b: str) -> bool:
    """Case-folded, the two names differ by exactly ONE substitution, insertion or deletion (never equal, never empty)."""
    x, y = (a or "").casefold(), (b or "").casefold()
    if not x or not y or x == y:
        return False
    if len(x) == len(y):
        return sum(1 for p, q in zip(x, y, strict=True) if p != q) == 1
    long, short = (x, y) if len(x) > len(y) else (y, x)
    return _one_char_insert(long, short) is not None


def subclass(a: str, b: str) -> str:
    """The C1L edit sub-class of a one-character pair (first match wins; symmetric)."""
    a, b = a.casefold(), b.casefold()
    if len(a) == len(b):
        d = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
        if d and all({_script(x), _script(y)} == {"cyrillic", "latin"} for x, y in d):
            return "cross_script"
    ta, tb = _TOKEN_SPLIT.split(a), _TOKEN_SPLIT.split(b)
    if len(ta) == len(tb):
        diff = [(x, y) for x, y in zip(ta, tb, strict=True) if x != y]
        if len(diff) == 1 and all(
            _ROMAN.match(t) or (len(t) == 1 and t.isalpha()) for t in diff[0]
        ):
            return "successor_designator"
    long, short = (a, b) if len(a) > len(b) else (b, a)
    i = _one_char_insert(long, short)
    if i is not None and i in (0, len(long) - 1) and not long[i].isalnum():
        return "sigil"
    if i is not None and long[i] == "s":
        return "s_insertion"
    if i is not None and not long[i].isalnum():
        return "separator_swap"
    if len(a) == len(b):
        d = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
        if len(d) == 1 and not (d[0][0].isalnum() and d[0][1].isalnum()):
            return "separator_swap"
    return "letter_other"


def _validated(classes: Iterable[str]) -> frozenset[str]:
    got = frozenset(classes)
    unknown = sorted(got - CLASSES)
    if unknown:
        raise ValueError(f"unknown one-character class(es) {unknown}; known: {sorted(CLASSES)}")
    return got


def classes_from_config(cfg: Mapping[str, Any] | None) -> frozenset[str] | None:
    """``[resolution].one_char_guard_classes`` as a validated set, or None when the key is absent (the guard is dark)."""
    from km.common.config import cfg_value

    raw = cfg_value(dict(cfg or {}), CONFIG_KEY, None)
    if raw is None:
        return None
    if not isinstance(raw, list | tuple) or not all(isinstance(x, str) for x in raw):
        raise ValueError(f"{CONFIG_KEY} must be a list of class names, got {raw!r}")
    return _validated(raw)


def one_char_guard_reason(
    surface: str, candidate_forms: Iterable[str] | None, *, classes: Iterable[str] | None
) -> Reason | None:
    """Should a bind of ``surface`` to a candidate with these forms be DIVERTED (OI-457)?

    ``Reason("one_char_<class>", form)`` for the first candidate form that is a one-character edit of ``surface`` whose
    sub-class is configured; None when no class is configured (dark), when the surface is already a form of the candidate
    (a re-encounter, never a merge), or when no form qualifies.
    """
    if not classes:
        return None
    wanted = _validated(classes)
    forms = [f for f in (candidate_forms or []) if f]
    if not surface or not forms:
        return None
    s = surface.casefold()
    if any(f.casefold() == s for f in forms):
        return None
    # The two END-LETTER classes read class_view, so their re-encounter test reads it too (review MINOR-2, s143-namegd):
    # a surface whose view equals the view of ANY candidate form (a known form met again with other punctuation or
    # spacing) is never diverted by them. Scoped to these two classes only: on the raw exemption above it would read
    # "&foo" / "foo" and "foo-bar" / "foo bar" as re-encounters and silence the sigil and separator_swap classes.
    end_letter_open = class_view(surface) not in {class_view(f) for f in forms}
    for form in forms:
        if (
            end_letter_open
            and ARABIC_SCRIPT_END_LETTER in wanted
            and is_arabic_script_end_letter(surface, form)
        ):
            return Reason(reason=f"one_char_{ARABIC_SCRIPT_END_LETTER}", form=form)
        if (
            end_letter_open
            and LATIN_CYRILLIC_END_LETTER in wanted
            and is_latin_cyrillic_end_letter(surface, form)
        ):
            return Reason(reason=f"one_char_{LATIN_CYRILLIC_END_LETTER}", form=form)
        if is_one_char_edit(surface, form):
            cls = subclass(surface, form)
            if cls in wanted:
                return Reason(reason=f"one_char_{cls}", form=form)
    return None
