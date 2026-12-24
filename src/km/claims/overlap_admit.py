"""OI-1250 F-A (session 147, controller D-2375; REPORT-OI1250-r0 section 6, REVIEW-OI1250-r0 m-3 / m-6): a fact the #11
overlap-ownership rule drops from a NON-owning chunk is HELD, not discarded, and is ADMITTED after every pass of the
document only if the document kept no claim with a loosely equal VALUE.

Addendum #11 accepted a residual: "if the previous chunk's extraction missed a fully-contained overlap claim that the next
chunk caught, that claim is lost until re-extraction". The OI-1250 investigation measured it on the small store (348
facts whose value the document stores nowhere, 1.7 per document) and showed the owner is never blind to the text: two
looks at the same overlap each find facts the other misses. F-A keeps the ownership rule (a fact the owner DID keep is
never stored twice) and closes the residual for a value the document does not have.

THE HOLD (:mod:`km.claims.extract`): at both ownership drop exits the dropped claim is minted exactly as a kept claim
is (its claim_id hashes over the chunk it is attributed to, its span is the grounded span, under v2 its support record
rides along) and handed to the staging loop instead of being discarded. Counters, the capture's outcome vocabulary and
every kept claim are unchanged: the capture record still reads ``overlap_dropped`` and gains ``held_claim_id``; the pass
payload gains ``overlap_held`` only when something was held.

THE RULE (:func:`admit`, pure): after all passes, a held claim (unique by claim_id, its held passes unioned) is admitted
iff NO kept claim of the document carries a loosely equal value (:func:`loose_equal`): numerals are read by the support
validator's OWN value reader (``km.claims.support._value_numerals``, the validator's ``_Numeral.matches`` in both
directions), and a value with a different number is never equal (m-3); a text value is equal when folded-equal, when one
contains the other (>= 3 characters) or when the value_norm agrees. The entity is NOT compared (the folded-equality rule
of the filed note would re-admit ~900 near-duplicates). Admitted claims are de-duplicated among themselves on (span,
folded value, folded entity): a confirmed one stands, then the one held in the most passes, then the lowest claim_id.

``overlap-admit-2`` (OI-1341, D-3692, D-3708; the on/off replay of the larger ingest and its reviews):

* TWO CHUNK LABELS, ONE COMPARISON (:func:`same_value`): two values are always read under the SAME fold rules, the
  Persian ones when only one side's chunk is read so. Rule 1 folded each value under its own chunk's label, so one Persian
  value from an ``fa`` chunk and from a ``mixed`` / ``en`` chunk never compared equal (44 exact copies were admitted).
* A VALUE THAT IS THE THING ITSELF SAYS NOTHING (:func:`names_itself`): "Alpha | name | Alpha" is not admitted, unless the
  fact carries a condition.
* COPIES ARE DECIDED TOGETHER (:func:`_same_copy`: one span, one value, one thing): a copy of a held claim whose value is
  kept is value-kept too, and of the copies left the confirmed one stands, whatever the order they arrive in. Two things
  that share a value on one line are two facts, and both are admitted. A fact an earlier run admitted, standing on a chunk
  this run does not rewrite, is one of those copies' peers, not a kept fact, so a partial re-extract admits what the first
  extraction did.
* NO RESTATEMENT TEST. One was built and taken out (D-3708): a share of common characters reads a changed word, number or
  negation in a long value as the same statement. A fact said again in other words is admitted.

``overlap-admit-3`` (OI-1367, D-3728): A YES/NO FACT IS NOT ITS VALUE. "true" equals every other "true" of the document, so
rule 2 refused nearly every held yes/no fact, whatever it stated. With a yes/no fact on either side, a kept fact keeps a
held one out (:func:`same_fact`) only when the held one is not confirmed or the kept one is too (:func:`_outranks`,
D-3707, D-3750), their answers do not differ (:func:`_answers_differ`) and

* it CARRIES THE VALUE'S WORDS on the same line (:func:`_carries`), whatever thing it files them under: they still stand in
  the store. Accepted cost: of a line that says one thing of several ("A, B and C are exempt") only the kept ones stand; or
* it is about ONE THING, ONE PROPERTY and ONE SCOPE (:meth:`Fact.statement`) and lacks no word of the held value: one
  property of one thing ("prohibition") can hold of several matters; or
* the held value is a bare answer ("yes") and the kept fact has every word of its thing, property and scope, on its line.

Held facts are compared with one another by the last two only (:func:`_states`): two things of one line are two facts.
The property is the claim's own wording: a canonical ``attribute_hint`` files several properties under one name.
Known limit: the answers are told apart by polarity and by the negation words of ``km.claims.support``. Its tables lack a
few (Arabic and Persian "ghayr", the Japanese verb endings), so there "permitted" is still kept out by a "not permitted" on its
line that the extractor marked as an affirmation, unless only the held fact is confirmed.

``overlap-admit-4`` (OI-1373, D-3771): A CONFIRMED FACT IS NEVER KEPT OUT BY AN UNCONFIRMED ONE, facts in words included
(rule 3 had it for yes/no facts only). When both say the same, both stand: the unconfirmed one belongs to a passage that a
partial re-extract of the other's may not read again, and the two are one claim cluster.

THE STAMP: an admitted claim carries ``overlap_admit`` = ``{"rule": RULE, "owner_chunk_id", "via"}`` in its staged
payload record (``km.chunk_extractions.payload.claims[]``); a held claim not admitted rides the payload under
``overlap_held`` with ``overlap_owner_chunk_id`` and ``overlap_reason``. :func:`plan_removal` / :func:`run_removal`
(CLI ``km claims overlap-admitted``) list every stamped claim and remove them in one audited act.

THE LEVER: ``[extraction].overlap_admit`` (strict boolean; code default False = today's path byte for byte).
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from km.claims import support_folds
from km.claims.grounding import ground_claim
from km.claims.support import (
    BOUNDARY_KEY,
    SupportSpanError,
    Verdict,
    _Numeral,
    _value_numerals,
    read_cues,
)
from km.claims.types import StagedClaim
from km.common import fa_fold

logger = logging.getLogger(__name__)

#: The admission rule's stamp (``overlap_admit.rule`` on every admitted claim; the extract marker's ``rule``).
RULE = "overlap-admit-4"
#: ``[extraction]`` lever: hold + admit (True) or today's drop (False, the code default).
LEVER_KEY = "overlap_admit"
#: The staged-claim field carrying the stamp (``StagedClaim.overlap_admit``) and the payload key of the held claims.
STAMP_KEY = "overlap_admit"
HELD_KEY = "overlap_held"
#: A held payload record's owner (the predecessor text chunk that owns the span under #11) and why it was not admitted.
OWNER_KEY = "overlap_owner_chunk_id"
REASON_KEY = "overlap_reason"
REASON_VALUE_KEPT = "value_kept"
REASON_OWN_THING = "value_is_the_thing"
REASON_DUPLICATE = "duplicate"
REASON_WITHDRAWN = "withdrawn"
#: The admission's own reasons, counted by name in the marker, the capture header and the backfill's totals.
REASONS = (REASON_VALUE_KEPT, REASON_OWN_THING, REASON_DUPLICATE)
#: ``documents.meta`` marker of an extract run taken with the lever on (ids and counts only).
MARKER_KEY = "extract_overlap_admit"
#: Where an admission was made.
VIA_EXTRACT = "extract"
VIA_BACKFILL = "backfill"
#: audit actions (one row per document per act)
BACKFILL_ACTION = "claim.overlap_admit_backfill"
REMOVE_ACTION = "claim.overlap_admit_remove"
#: id lists in markers and audit rows are bounded; the counts are always exact
ID_CAP = 500

_DIGIT = re.compile(r"\d")
#: One word of a folded text: a Han or kana character, else a run of letters and digits ("1.5" stays one).
_HAN_KANA = r"\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f"
_WORD = re.compile(rf"[{_HAN_KANA}]|[^\W{_HAN_KANA}]+(?:(?<=\d)[^\w\s](?=\d)[^\W{_HAN_KANA}]+)*")
_STAGED_FIELDS = frozenset(f.name for f in fields(StagedClaim))


class OverlapAdmitRefused(RuntimeError):
    """The act cannot run as asked (lever on, no reason, a document's pipeline in flight); nothing was written."""


# --------------------------------------------------------------------------------------- the lever
def enabled(ext: Mapping[str, Any] | None) -> bool:
    """``[extraction].overlap_admit``, read STRICTLY (a non-boolean raises before any model call)."""
    val = (ext or {}).get(LEVER_KEY, False)
    if not isinstance(val, bool):
        raise ValueError(f"[extraction].{LEVER_KEY} must be a boolean, got {val!r}")
    return val


# --------------------------------------------------------------------------------------- the value rule
@dataclass(frozen=True)
class ValueKey:
    """A claim's value as the rule compares it: its numerals (the validator's value reader), its folded text and its
    folded value_norm ("" when absent)."""

    nums: tuple[_Numeral, ...]
    folded: str
    norm: str


def _norm_text(value_norm: object, rules: support_folds.FoldRules) -> str:
    if value_norm is None or value_norm == "" or value_norm == {} or value_norm == []:
        return ""
    s = (
        value_norm
        if isinstance(value_norm, str)
        # jsonb re-orders object keys: a canonical spelling so a stored payload and a fresh claim compare alike
        else json.dumps(value_norm, sort_keys=True, ensure_ascii=False, default=str)
    )
    return support_folds.fold(s, rules=rules)


def _rules(language: object) -> support_folds.FoldRules:
    """The fold rules a claim's VALUE is read under: its chunk language label's (the label alone, so the extract path and
    the backfill read alike; a ``mixed`` chunk's plurality is not carried on a staged claim, so it reads the default
    rules). The ONE selector read of this module (tests/unit/claims/test_stage_claim_fa_fold.py pins every reader of the
    selector: this one reads claim VALUES for the admission and never reaches the validator)."""
    return support_folds.rules_for_language(language)


def value_key(value_raw: object, value_norm: object, language: object) -> ValueKey:
    """The comparison key of one claim's value, read under ITS chunk language's fold rules (:func:`_rules`: e.g. an fa
    claim's Persian digits fold to ASCII exactly as the validator reads an fa value)."""
    return _value_key(value_raw, value_norm, _rules(language))


def _value_key(value_raw: object, value_norm: object, rules: support_folds.FoldRules) -> ValueKey:
    raw = str(value_raw or "")
    # the validator's own gate (support._read_fields): numerals are read only from a value that holds a digit
    nums = _value_numerals(raw, rules) if _DIGIT.search(raw) else ()
    return ValueKey(nums, support_folds.fold(raw, rules=rules), _norm_text(value_norm, rules))


class Fact:
    """One claim as the admission compares it, the same from a staged claim and from its payload record. Its readings are
    cached per fold, since a document's facts are compared many times. ``rules``: its chunk label's fold; a label that
    only adds negation cues folds as the default (``guard_rules``), so a document has at most two folds."""

    __slots__ = (
        "_bare",
        "_negated",
        "_statements",
        "_values",
        "_words",
        "admitted",
        "confirmed",
        "cues",
        "end",
        "entity",
        "polarity",
        "property",
        "quote",
        "recovered",
        "rules",
        "scope",
        "start",
        "value_norm",
        "value_raw",
        "yes_no",
    )

    def __init__(self, claim: StagedClaim | Mapping[str, Any]) -> None:
        rec: Mapping[str, Any] = vars(claim) if isinstance(claim, StagedClaim) else claim
        #: the label's own rules, for its negation words; ``rules`` is the fold the texts are compared under
        self.cues = _rules(rec.get("language"))
        self.rules = self.cues.guard_rules()
        self.value_raw = str(rec.get("value_raw") or "")
        self.value_norm = rec.get("value_norm")
        self.yes_no = rec.get("value_type") == "boolean"
        self.entity = str(rec.get("entity_surface") or "")
        self.property = str(rec.get("attribute_surface") or "")
        self.polarity = rec.get("polarity")
        self.quote = str(rec.get("quote") or "")
        #: the conditions that say something
        self.scope = [
            (str(k), s)
            for k, v in (rec.get("scope") or {}).items()
            if v is not None and (s := str(v).strip())
        ]
        self.start = int(rec.get("char_start") or 0)
        self.end = int(rec.get("char_end") or 0)
        self.admitted = is_admitted(rec)
        support = rec.get("support")
        self.recovered = _recovered(support)
        #: the v2 support check's verdict (False for every fact of a v1 run: no fact outranks another there)
        self.confirmed = (
            isinstance(support, Mapping) and support.get("verdict") == Verdict.SUPPORTED
        )
        self._values: dict[support_folds.FoldRules, ValueKey] = {}
        self._statements: dict[support_folds.FoldRules, tuple[object, ...]] = {}
        self._words: dict[support_folds.FoldRules, tuple[frozenset[str], frozenset[str]]] = {}
        self._bare: dict[support_folds.FoldRules, bool] = {}
        self._negated: dict[support_folds.FoldRules, bool] = {}

    def value(self, rules: support_folds.FoldRules) -> ValueKey:
        got = self._values.get(rules)
        if got is None:
            got = self._values[rules] = _value_key(self.value_raw, self.value_norm, rules)
        return got

    def statement(self, rules: support_folds.FoldRules) -> tuple[object, ...]:
        """What the fact is about: its thing, its property and its conditions."""
        got = self._statements.get(rules)
        if got is None:

            def read(s: str) -> str:
                folded = support_folds.fold(s, rules=rules)
                return _solid(folded) or folded

            got = self._statements[rules] = (
                read(self.entity),
                read(self.property),
                frozenset((read(k), read(v)) for k, v in self.scope),
            )
        return got

    def words(self, rules: support_folds.FoldRules) -> tuple[frozenset[str], frozenset[str]]:
        """The words of the thing and the property, and the words of the value."""
        got = self._words.get(rules)
        if got is None:
            got = self._words[rules] = (
                _words(f"{self.entity} {self.property}", rules),
                _words(self.value_raw, rules),
            )
        return got

    def bare(self, rules: support_folds.FoldRules) -> bool:
        """Whether a yes/no value is only the answer: one of :data:`_ANSWERS`, also where the line spells it ("Wi-Fi: yes,
        Bluetooth: yes"), or a value no word of which stands in the cited line."""
        if not self.yes_no:
            return False
        got = self._bare.get(rules)
        if got is None:
            got = self._bare[rules] = self.value(rules).folded in _ANSWERS or self.words(rules)[
                1
            ].isdisjoint(_words(self.quote, rules))
        return got

    def negated(self, cues: support_folds.FoldRules) -> bool:
        """Whether the value holds a negation word, as the support check reads one (:func:`km.claims.support.read_cues`: not
        the "No" of "No. 5", nor the Portuguese "no" that says "in the")."""
        got = self._negated.get(cues)
        if got is None:
            view = support_folds.fold_text(self.value_raw, rules=cues)
            got = self._negated[cues] = bool(read_cues(view, cues))
        return got


#: The values that are an answer and nothing else, folded
_ANSWERS = frozenset(
    "yes no true false да нет так ні sí si não nao sim sì ja nein oui non نعم لا بله خیر 是 否 はい いいえ".split()
)


def _words(s: str, rules: support_folds.FoldRules) -> frozenset[str]:
    return frozenset(_WORD.findall(support_folds.fold(s, rules=rules)))


#: Punctuation that separates or encloses (besides the dash, bracket and quote categories): two spellings of one name
#: may differ in it. Every other sign stays ("C++" is not "C", "5 %" is not "5"), and so does a separator between two digits
#: ("1.5" is not "15").
_SEPARATORS = frozenset(".,;:!?\u2026'\"\u060c\u061b\u061f\u3001\u3002\u00b7\u30fb")
_SEPARATOR_CATEGORIES = frozenset(
    {"Pc", "Pd", "Ps", "Pe", "Pi", "Pf", "Zs", "Zl", "Zp", "Cc", "Cf"}
)


def _solid(folded: str) -> str:
    """A folded text without its spaces, separating punctuation, format characters and Arabic vowel marks: one name spelled
    with a hyphen, a space, a half-space or solid reads the same, in a script with word spaces or not. A separator between
    two digits is part of the number and stays."""

    def dropped(i: int, c: str) -> bool:
        if c.isalnum():
            return False
        if c in fa_fold.ARABIC_MN:
            return True
        if c not in _SEPARATORS and unicodedata.category(c) not in _SEPARATOR_CATEGORIES:
            return False
        return not (folded[i - 1 : i].isdigit() and folded[i + 1 : i + 2].isdigit())

    return "".join(c for i, c in enumerate(folded) if not dropped(i, c))


def names_itself(f: Fact) -> bool:
    """Whether a fact's value is only its own thing's name (OI-1341): it states nothing about the thing. A fact with a
    condition does ("Alpha | name | Alpha, until 2031"), and so does a yes/no fact: its property holds."""
    if f.scope or f.yes_no:
        return False
    value = _solid(support_folds.fold(f.value_raw, rules=f.rules))
    return bool(value) and value == _solid(support_folds.fold(f.entity, rules=f.rules))


def _shared_rules(a: Fact, b: Fact) -> support_folds.FoldRules:
    """The ONE fold two facts are compared under. A document has at most two (:class:`Fact`); when they differ, one side is
    read under the Persian rules, and both are: the default fold leaves the Arabic decimal mark as it is, and it then parts
    a number in two as a slash does ("1٫5" would equal "1/5")."""
    return b.rules if a.rules is support_folds.DEFAULT_RULES else a.rules


def same_value(a: Fact, b: Fact) -> bool:
    """Whether two facts' values are loosely equal, both read under the same rules (OI-1341), so a value an fa chunk and a
    mixed chunk both hold equals itself."""
    rules = _shared_rules(a, b)
    return loose_equal(a.value(rules), b.value(rules))


def same_fact(held: Fact, kept: Fact) -> bool:
    """Whether a kept fact keeps a held one out: their values are loosely equal, whatever they are about
    (:func:`same_value`). With a yes/no fact on either side the value alone says nothing (OI-1367): the kept fact must
    state the held one (:func:`_states`) or carry its words on the same line (:func:`_carries`)."""
    if _outranks(held, kept):
        return False
    if not (held.yes_no or kept.yes_no):
        return same_value(held, kept)
    return _states(held, kept) or _carries(held, kept)


def _outranks(a: Fact, b: Fact) -> bool:
    """A confirmed fact is never kept out by an unconfirmed one (D-3707, D-3750, OI-1373)."""
    return a.confirmed and not b.confirmed


def _answers_differ(a: Fact, b: Fact, rules: support_folds.FoldRules) -> bool:
    """Two answers are two facts, and so are "allowed" and "not allowed", which holds its words. The extractor marks many a
    negated sentence as an affirmation, also a yes/no one, so of two affirmations the one with a negation word is the other
    answer. Both are read under one table of negation words, as their texts are (:func:`_shared_rules`)."""
    x, y = a.value(rules), b.value(rules)
    if x.folded == y.folded:
        return False
    if a.yes_no and b.yes_no and x.norm and y.norm:
        if x.norm != y.norm:
            return True
        if a.polarity != b.polarity:
            return False
    if a.polarity != b.polarity or a.polarity != "affirms":
        return a.polarity != b.polarity
    default = support_folds.DEFAULT_RULES
    return a.negated(b.cues if a.cues is default else a.cues) != b.negated(
        a.cues if b.cues is default else b.cues
    )


def _one_line(a: Fact, b: Fact) -> bool:
    return a.start < b.end and b.start < a.end


def _carries(held: Fact, kept: Fact) -> bool:
    """Whether a kept fact on the held one's line has its value's words, as they are, in its own value (D-3728). A bare
    answer has no words of the line: "yes" about one thing does not stand in "yes" about another."""
    rules = _shared_rules(held, kept)
    return (
        _one_line(held, kept)
        and not held.bare(rules)
        and not _answers_differ(held, kept, rules)
        and held.value(rules).folded in kept.value(rules).folded
        and held.words(rules)[1] <= kept.words(rules)[1]
    )


def _states(a: Fact, b: Fact) -> bool:
    """Whether ``b`` states ``a`` (a yes/no fact on either side): the same answer about the same thing, property and scope,
    no word of ``a``'s value missing; or, when ``a`` is a bare answer (:meth:`Fact.bare`), on one line and with every word
    of its thing, property and conditions (one that ``b`` carries too is not missing)."""
    rules = _shared_rules(a, b)
    same = _same_statement(a, b)
    if not (same or (_one_line(a, b) and a.bare(rules))) or _answers_differ(a, b, rules):
        return False
    about, value = a.words(rules)
    said = frozenset[str]().union(*b.words(rules))
    if same:
        return a.bare(rules) or value <= said
    conditions = _words(" ".join(v for k, v in a.scope if (k, v) not in b.scope), rules)
    return about | conditions <= said


def _same_statement(a: Fact, b: Fact) -> bool:
    rules = _shared_rules(a, b)
    return a.statement(rules) == b.statement(rules)


def _same_numerals(a: tuple[_Numeral, ...], b: tuple[_Numeral, ...]) -> bool:
    """The two values carry the same numerals, in order: each pair is an occurrence of the other under the validator's
    ONE numeral matcher (``_Numeral.matches``; both directions, so an identifier prefix must agree)."""
    return len(a) == len(b) and all(
        x.matches(y) and y.matches(x) for x, y in zip(a, b, strict=True)
    )


def loose_equal(a: ValueKey, b: ValueKey) -> bool:
    """Whether two values are loosely equal (REPORT-OI1250-r0 section 3's L1 value rule, with REVIEW m-3's correction).

    * Both carry numerals: equal iff the numerals are the same (:func:`_same_numerals`) -- "1,000" = "1000", "5 %" =
      "5%", "5" = "5 kg"; a value with a DIFFERENT number is never equal, whatever its text or value_norm ("100" is not
      "1000" though one contains the other).
    * Exactly one carries numerals: equal only on an equal, non-empty value_norm.
    * Neither: folded-equal, or one contains the other (both at least 3 characters), or an equal non-empty value_norm.
    """
    if a.nums or b.nums:
        if a.nums and b.nums:
            return _same_numerals(a.nums, b.nums)
        return bool(a.norm) and a.norm == b.norm
    if a.folded == b.folded:
        return True
    if min(len(a.folded), len(b.folded)) >= 3 and (a.folded in b.folded or b.folded in a.folded):
        return True
    return bool(a.norm) and a.norm == b.norm


# --------------------------------------------------------------------------------------- held claims
@dataclass(frozen=True)
class HeldClaim:
    """One held claim: minted as a kept claim would be (``claim``; its ``sighting_passes`` are the passes it was held
    in), the chunk it is attributed to (its claim_id hashes over it) and the predecessor text chunk that owns its span."""

    claim: StagedClaim
    chunk_id: str
    owner_chunk_id: str | None


def staged_record(sc: StagedClaim) -> dict:
    """``asdict(sc)`` for a chunk_extractions payload: WITHOUT ``support`` / ``overlap_admit`` when they are None, so a
    claim that carries neither is byte for byte today's record."""
    d = asdict(sc)
    for k in ("support", STAMP_KEY):
        if d.get(k) is None:
            d.pop(k, None)
    return d


def staged_from_record(rec: Mapping[str, Any]) -> StagedClaim:
    """A StagedClaim from a staged payload record, ignoring keys that are not dataclass fields (a held record's
    ``overlap_owner_chunk_id`` / ``overlap_reason``)."""
    return StagedClaim(**{k: v for k, v in rec.items() if k in _STAGED_FIELDS})


def held_record(h: HeldClaim, reason: str | None = None) -> dict:
    """The payload record of a held claim (``payload.overlap_held[]``)."""
    rec = staged_record(h.claim)
    rec[OWNER_KEY] = h.owner_chunk_id
    if reason is not None:
        rec[REASON_KEY] = reason
    return rec


def held_from_record(rec: Mapping[str, Any], chunk_id: object) -> HeldClaim:
    owner = rec.get(OWNER_KEY)
    return HeldClaim(staged_from_record(rec), str(chunk_id), str(owner) if owner else None)


def stamp(owner_chunk_id: str | None, via: str, extra: Mapping[str, Any] | None = None) -> dict:
    return {"rule": RULE, "owner_chunk_id": owner_chunk_id, "via": via, **(dict(extra or {}))}


def is_admitted(rec: Mapping[str, Any]) -> bool:
    """Does a staged payload record carry the admission stamp?"""
    st = rec.get(STAMP_KEY)
    return isinstance(st, Mapping) and st.get("rule") is not None


# --------------------------------------------------------------------------------------- admission
@dataclass
class Admission:
    """The outcome of :func:`admit`: the admitted claims (stamped, in document order), the held claims not admitted with
    their reason, and counts."""

    admitted: list[HeldClaim] = field(default_factory=list)
    not_admitted: list[tuple[HeldClaim, str]] = field(default_factory=list)

    @property
    def held(self) -> int:
        return len(self.admitted) + len(self.not_admitted)

    def counts(self) -> dict[str, int]:
        return {
            "held": self.held,
            "admitted": len(self.admitted),
            **{reason: sum(1 for _, r in self.not_admitted if r == reason) for reason in REASONS},
        }

    def admitted_by_chunk(self) -> dict[str, list[StagedClaim]]:
        out: dict[str, list[StagedClaim]] = {}
        for h in self.admitted:
            out.setdefault(h.chunk_id, []).append(h.claim)
        return out

    def held_records_by_chunk(self) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for h, reason in self.not_admitted:
            out.setdefault(h.chunk_id, []).append(held_record(h, reason))
        return out


def _same_copy(a: Fact, b: Fact) -> bool:
    """One span, one value, one thing: the copies held by two chunks, which may carry two labels (:func:`_shared_rules`).
    With a yes/no fact, one span and one statement (:func:`_states`): a line can hold several of one thing."""
    if (a.start, a.end) != (b.start, b.end):
        return False
    if a.yes_no or b.yes_no:
        return _states(a, b)
    rules = _shared_rules(a, b)
    return a.value(rules).folded == b.value(rules).folded and support_folds.fold(
        a.entity, rules=rules
    ) == support_folds.fold(b.entity, rules=rules)


def _takes_with_it(kept: Fact, copy: Fact) -> bool:
    """Whether a value-kept held claim makes its copy value-kept: only one of its own kind, since a fact in words is kept
    out by its value alone and a yes/no fact is not, and never a confirmed fact by an unconfirmed one."""
    return kept.yes_no == copy.yes_no and not _outranks(copy, kept) and _same_copy(kept, copy)


def admit(
    held: Iterable[HeldClaim],
    kept: Iterable[Fact],
    *,
    via: str,
    stamp_extra: Mapping[str, Any] | None = None,
) -> Admission:
    """THE RULE. ``held``: the document's held claims, unique by claim_id (a caller unions the passes); ``kept``: EVERY kept
    claim of the document, the ones an earlier run admitted included (:attr:`Fact.admitted`: they are peers of the held
    ones, below), the ones the Farsi safe form recovered left out by the caller (they keep nothing out). Pure and deterministic: the result does not depend on the input order.

    First each held claim against the kept facts, a copy of a value-kept one with it; then the ones left against one another
    and the standing admissions, for copies only."""
    uniq: dict[str, HeldClaim] = {}
    for h in held:
        prev = uniq.get(h.claim.claim_id)
        if prev is None or len(h.claim.sighting_passes) > len(prev.claim.sighting_passes):
            uniq[h.claim.claim_id] = h
    facts = list(kept)
    kept_facts = [k for k in facts if not k.admitted]
    #: every admitted fact so far: a copy of any of them is a duplicate (named `let_in`: tests/unit/graph/test_cf1_inert.py
    #: reads the graph column's name assigned as a reader)
    let_in = [k for k in facts if k.admitted]
    out = Admission()
    pairs = [(h, Fact(h.claim)) for h in uniq.values()]
    in_kept = [any(same_fact(f, k) for k in kept_facts) for _, f in pairs]
    # W1-7 S1: a recovered claim keeps no today-path copy out
    kept_held = [f for (_, f), hit in zip(pairs, in_kept, strict=True) if hit and not f.recovered]
    left: list[tuple[HeldClaim, Fact]] = []
    for (h, fact), hit in zip(pairs, in_kept, strict=True):
        if hit or any(_takes_with_it(k, fact) for k in kept_held):
            out.not_admitted.append((h, REASON_VALUE_KEPT))
        elif names_itself(fact):
            out.not_admitted.append((h, REASON_OWN_THING))
        else:
            left.append((h, fact))
    # W1-7 S6 (REVIEW-W17-code n-FA2): a today-path claim goes before any safe-form (recovered) copy of it
    left.sort(
        key=lambda x: (
            x[1].recovered,
            not x[1].confirmed,
            -len(x[0].claim.sighting_passes),
            x[1].start,
            x[1].end,
            x[0].claim.claim_id,
        )
    )
    for h, fact in left:
        # of two held copies the confirmed one comes first, so only a standing one can be outranked here, or a today-path one
        # by its safe-form copy, which yields all the same (S6)
        if any(
            _same_copy(fact, s) and ((fact.recovered and not s.recovered) or not _outranks(fact, s))
            for s in let_in
        ):
            out.not_admitted.append((h, REASON_DUPLICATE))
        else:
            let_in.append(fact)
            st = stamp(h.owner_chunk_id, via, stamp_extra)
            out.admitted.append(replace(h, claim=replace(h.claim, overlap_admit=st)))
    out.admitted.sort(key=lambda h: (h.claim.char_start, h.claim.char_end, h.claim.claim_id))
    out.not_admitted.sort(
        key=lambda x: (x[0].claim.char_start, x[0].claim.char_end, x[0].claim.claim_id)
    )
    return out


def assert_grounded(adm: Admission, canon: str) -> None:
    """INV.01 AT ADMISSION (brief item 2): every admitted claim's span is the canon slice, exactly (``ground_claim``).
    The hold grounded it already; a failure here is a code defect and raises ``SupportSpanError``, as the v2 staging
    does (the stage rolls back: never a silent admit, never a silent drop)."""
    for h in adm.admitted:
        c = h.claim
        if not ground_claim(canon, c.char_start, c.char_end, c.quote):
            raise SupportSpanError(
                f"admitted span {c.char_start}-{c.char_end} does not ground on canon (claim {c.claim_id})"
            )


def _recovered(support: object) -> bool:
    """W1-7 / OI-1132: a claim the Farsi safe form recovered (its support record carries the boundary key), as
    ``extract._is_recovered`` reads it."""
    return isinstance(support, dict) and support.get(BOUNDARY_KEY) is not None


def union_held(per_pass: Iterable[tuple[int, Iterable[HeldClaim]]]) -> list[HeldClaim]:
    """The held claims of a document's VALID passes, unique by claim_id, each with ``sighting_passes`` = the sorted valid
    pass numbers it was held in (the kept claims' Tier-1 union, :func:`km.claims.extract._merge_pass`)."""
    acc: dict[str, tuple[HeldClaim, set[int]]] = {}
    for pass_no, hs in per_pass:
        for h in hs:
            got = acc.get(h.claim.claim_id)
            if got is None:
                acc[h.claim.claim_id] = (h, {pass_no})
            elif _recovered(got[0].claim.support) != _recovered(h.claim.support):
                # W1-7 S6 (DESIGN-W17-SAFE-r1 2.4, extract._merge_pass): today's sighting wins the tie in either order and
                # a safe-form (recovered) sighting adds NO pass to it
                if _recovered(got[0].claim.support):
                    acc[h.claim.claim_id] = (h, {pass_no})
            else:
                got[1].add(pass_no)
    return [
        replace(h, claim=replace(h.claim, sighting_passes=sorted(passes)))
        for h, passes in (acc[k] for k in sorted(acc))
    ]


def marker(adm: Admission | None, *, partial: dict | None = None) -> dict:
    """The ``documents.meta.extract_overlap_admit`` record of an extract run taken with the lever on: the rule, the counts
    and the admitted claim ids (bounded). Ids and counts only."""
    adm = adm or Admission()
    ids = [h.claim.claim_id for h in adm.admitted]
    out: dict[str, Any] = {
        "rule": RULE,
        **adm.counts(),
        "admitted_claim_ids": ids[:ID_CAP],
        "admitted_ids_truncated": max(0, len(ids) - ID_CAP),
    }
    if partial is not None:
        out["partial"] = partial
    return out


def partial_report(
    stored_records: Sequence[Mapping[str, Any]],
    stored_held: Sequence[HeldClaim],
    new_kept: Sequence[StagedClaim],
) -> dict[str, int]:
    """REPORT ONLY, for a partial (``only_chunks``) run: how the UNTOUCHED chunks' stored decisions read against the
    document's new kept set. Their payloads are not rewritten here (their claims are not re-resolved by this run); a full
    re-extract of the document, or the backfill, settles them.

    * ``untouched_held_admissible``: stored held claims no claim of the document now keeps out (:func:`same_fact`);
    * ``untouched_admitted_redundant``: stored admitted claims a re-extracted chunk's own claim would now keep out."""
    new_facts = [Fact(c) for c in new_kept if c.overlap_admit is None]
    adm = admit(stored_held, [*new_facts, *map(Fact, stored_records)], via=VIA_EXTRACT)
    redundant = sum(
        1
        for r in stored_records
        if is_admitted(r) and any(same_fact(f, k) for f in (Fact(r),) for k in new_facts)
    )
    return {
        "stored_claims": len(stored_records),
        "stored_held": len(stored_held),
        "untouched_held_admissible": len(adm.admitted),
        "untouched_admitted_redundant": redundant,
    }


# --------------------------------------------------------------------------------------- list / remove
#: the staged payloads carrying at least one stamped claim (the list's scope), narrowed to the documents that carry the
#: marker (every admission writes it in the same transaction, and a lever-off run of any scope removes it only when no
#: staged stamp of the document remains: _write_extract_overlap_marker, REVIEW-OI1250-FA-code m-2), then read through
#: chunk_extractions_doc_idx (MIG.06: no scan of every payload)
_LIST_SQL = text(
    "SELECT ce.doc_id::text AS doc_id, ce.chunk_id::text AS chunk_id, ce.payload"
    "  FROM km.documents d JOIN km.chunk_extractions ce ON ce.doc_id = d.doc_id"
    " WHERE d.meta ? :mk"
    "   AND (CAST(:doc AS uuid) IS NULL OR d.doc_id = CAST(:doc AS uuid))"
    "   AND jsonb_path_exists(ce.payload, '$.claims[*].overlap_admit')"
    " ORDER BY ce.doc_id, ce.chunk_id"
)
_JOBS_SQL = text(
    "SELECT stage, count(*) FROM km.jobs WHERE doc_id = CAST(:d AS uuid) AND status = ANY(CAST(:st AS text[]))"
    " GROUP BY stage ORDER BY stage"
)
_IN_FLIGHT = ("queued", "running")
_CONTRADICT_BATCH = 40


@dataclass
class RemovalPlan:
    doc_id: str
    #: chunk id -> the stamped claim ids in its payload
    by_chunk: dict[str, list[str]]
    #: of those, the ids minted in km.claims
    minted: list[str]
    vias: dict[str, int]
    jobs_in_flight: dict[str, int] = field(default_factory=dict)

    @property
    def claim_ids(self) -> list[str]:
        return sorted(c for ids in self.by_chunk.values() for c in ids)


@dataclass
class RemovalReport:
    applied: bool
    lever_on: bool
    by_doc: list[RemovalPlan]
    documents_applied: int = 0
    claims_removed: int = 0
    payload_records_withdrawn: int = 0
    pointers_orphaned: int = 0
    contradict_jobs: int = 0
    refused_documents: list[str] = field(default_factory=list)

    @property
    def stamped(self) -> int:
        return sum(len(d.claim_ids) for d in self.by_doc)


def plan_removal(conn: Connection, *, doc_id: str | None = None) -> list[RemovalPlan]:
    """Every staged claim carrying the stamp, grouped by document, with which of them km.claims holds and each
    document's queued / running jobs. Read only."""
    docs: dict[str, RemovalPlan] = {}
    for r in conn.execute(_LIST_SQL, {"doc": doc_id, "mk": MARKER_KEY}).mappings():
        dp = docs.setdefault(r["doc_id"], RemovalPlan(r["doc_id"], {}, [], {}))
        for c in (r["payload"] or {}).get("claims") or []:
            if is_admitted(c):
                dp.by_chunk.setdefault(r["chunk_id"], []).append(str(c["claim_id"]))
                via = str((c.get(STAMP_KEY) or {}).get("via"))
                dp.vias[via] = dp.vias.get(via, 0) + 1
    for d, dp in docs.items():
        ids = dp.claim_ids
        dp.minted = sorted(
            str(x)
            for x in conn.execute(
                text(
                    "SELECT claim_id FROM km.claims WHERE claim_id = ANY(:ids) AND doc_id = CAST(:d AS uuid)"
                ),
                {"ids": ids, "d": d},
            ).scalars()
        )
        dp.jobs_in_flight = {
            s: int(n) for s, n in conn.execute(_JOBS_SQL, {"d": d, "st": list(_IN_FLIGHT)})
        }
    return [docs[d] for d in sorted(docs)]


def withdraw_payload(payload: Mapping[str, Any], ids: set[str], *, reason: str) -> tuple[dict, int]:
    """``payload`` with every stamped claim in ``ids`` moved from ``claims`` to ``overlap_held`` (stamp dropped,
    ``overlap_reason`` = withdrawn, the reason kept), so a resolve of the staged payload never re-mints it."""
    claims = list(payload.get("claims") or [])
    keep: list[dict] = []
    moved: list[dict] = []
    for c in claims:
        if is_admitted(c) and str(c.get("claim_id")) in ids:
            st = dict(c.get(STAMP_KEY) or {})
            rec = {k: v for k, v in c.items() if k != STAMP_KEY}
            rec[OWNER_KEY] = st.get("owner_chunk_id")
            rec[REASON_KEY] = REASON_WITHDRAWN
            rec["overlap_withdrawn"] = {"reason": reason, "stamp": st}
            moved.append(rec)
        else:
            keep.append(c)
    out = {**payload, "claims": keep}
    if moved:
        out[HELD_KEY] = [*(payload.get(HELD_KEY) or []), *moved]
    return out, len(moved)


def _requeue_contradict(conn: Connection, entities: Sequence[str], rerun: str) -> int:
    from km.orchestrator.core import enqueue

    ents = sorted(set(entities))
    jobs = 0
    for i in range(0, len(ents), _CONTRADICT_BATCH):
        enqueue(
            conn,
            "contradict",
            doc_id=None,
            payload={"entity_ids": ents[i : i + _CONTRADICT_BATCH], "rerun": rerun},
        )
        jobs += 1
    return jobs


def remove_document(
    conn: Connection, dp: RemovalPlan, *, actor: str, reason: str
) -> dict[str, int]:
    """Remove one document's admitted claims, in the CALLER's transaction: the minted ones torn down at claim scope
    (:func:`km.claims.reextract.teardown_claims`: tensions flagged needs_reeval, NEVER deleted; inbound human
    supersessions filed as orphan review items; clusters recomputed; pages regenerated; since DEL-4 also its ACT-I shared
    steps: the re-ingest-in-place tension rule -- a settled row held or its machine act undone, never retracted, as the
    fact may return under its id -- and, behind [graph.pages].withdraw_on_nonpublish, the pages citing a removed claim
    taken off at commit), every stamped staged record
    withdrawn from its payload (:func:`withdraw_payload`), contradict requeued for the entities that lost claims, ONE
    audit row. Refuses while the document's pipeline is in flight (re-checked inside the writing transaction)."""
    from km.claims.reextract import teardown_claims

    jobs_now = {
        s: int(n) for s, n in conn.execute(_JOBS_SQL, {"d": dp.doc_id, "st": list(_IN_FLIGHT)})
    }
    if jobs_now:
        shown = ", ".join(f"{s}={n}" for s, n in sorted(jobs_now.items()))
        raise OverlapAdmitRefused(
            f"document {dp.doc_id}: the pipeline is in flight ({shown} queued/running); remove once its jobs are idle"
        )
    # REVIEW-OI1250-FA-code m-3: the plan was read in an earlier READ ONLY transaction; a re-extract (or resolve) that
    # finished in between moves the stamped set and the minted ids. Re-read both HERE, under lock, and act on them.
    locked = {
        str(r.chunk_id): r.payload
        for r in conn.execute(
            text(
                "SELECT chunk_id, payload FROM km.chunk_extractions WHERE doc_id = CAST(:d AS uuid)"
                " ORDER BY chunk_id FOR UPDATE"
            ),
            {"d": dp.doc_id},
        )
    }
    by_chunk: dict[str, list[str]] = {}
    for cid, payload in locked.items():
        for c in (payload or {}).get("claims") or []:
            if is_admitted(c):
                by_chunk.setdefault(cid, []).append(str(c["claim_id"]))
    all_ids = sorted(c for ids in by_chunk.values() for c in ids)
    minted = sorted(
        str(x)
        for x in conn.execute(
            text(
                "SELECT claim_id FROM km.claims WHERE claim_id = ANY(:ids) AND doc_id = CAST(:d AS uuid)"
            ),
            {"ids": all_ids, "d": dp.doc_id},
        ).scalars()
    )
    dp = replace(dp, by_chunk=by_chunk, minted=minted)
    td = teardown_claims(conn, uuid.UUID(dp.doc_id), dp.minted, actor=actor, via=REMOVE_ACTION)
    withdrawn = 0
    for chunk_id, ids in sorted(dp.by_chunk.items()):
        row = locked.get(chunk_id)
        if row is None:
            continue
        new, n = withdraw_payload(row, set(ids), reason=reason)
        if n:
            conn.execute(
                text(
                    "UPDATE km.chunk_extractions SET payload = CAST(:p AS jsonb) WHERE chunk_id = CAST(:c AS uuid)"
                ),
                {"p": json.dumps(new, ensure_ascii=False, default=str), "c": chunk_id},
            )
            withdrawn += n
    jobs = _requeue_contradict(conn, td["entities"], f"overlap_admit_remove:{dp.doc_id}")
    ids = dp.claim_ids
    conn.execute(
        text("INSERT INTO km.audit_log (actor, action, ref) VALUES (:a, :ac, CAST(:r AS jsonb))"),
        {
            "a": actor,
            "ac": REMOVE_ACTION,
            "r": json.dumps(
                {
                    "doc_id": dp.doc_id,
                    "rule": RULE,
                    "reason": reason,
                    "stamped": len(ids),
                    "claim_ids": ids[:ID_CAP],
                    "claim_ids_truncated": max(0, len(ids) - ID_CAP),
                    "chunks": sorted(dp.by_chunk),
                    "claims_removed": td["claims_deleted"],
                    "payload_records_withdrawn": withdrawn,
                    "pointers_orphaned": td["pointers_orphaned"],
                    "regen_jobs": td["regen_jobs"],
                    "contradict_jobs": jobs,
                },
                default=str,
            ),
        },
    )
    return {
        "removed": td["claims_deleted"],
        "withdrawn": withdrawn,
        "orphaned": td["pointers_orphaned"],
        "jobs": jobs,
    }


def run_removal(
    engine: Engine,
    *,
    apply: bool,
    actor: str,
    reason: str,
    lever_on: bool,
    doc_id: str | None = None,
    statement_timeout: str = "120s",
) -> RemovalReport:
    """The audited, dry-run-by-default removal of every admitted claim (or one document's). ``--apply`` REFUSES while
    ``[extraction].overlap_admit`` is on (a re-extract would admit them again: switch the lever off first, owner act,
    full worker restart) and without a reason. One transaction per document."""
    if apply and lever_on:
        raise OverlapAdmitRefused(
            f"--apply refused: [extraction].{LEVER_KEY} is on -- a re-extract would admit the claims again. Switch it "
            "off (owner act, full worker restart) first; drop --apply for the dry run."
        )
    if apply and not reason.strip():
        raise OverlapAdmitRefused("--apply needs --reason (it is recorded on every audit row)")
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(
            text("SELECT set_config('statement_timeout', :t, true)"), {"t": statement_timeout}
        )
        docs = plan_removal(conn, doc_id=doc_id)
        conn.rollback()
    rep = RemovalReport(applied=apply, lever_on=lever_on, by_doc=docs)
    if not apply:
        return rep
    for dp in docs:
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("SELECT set_config('statement_timeout', :t, true)"),
                    {"t": statement_timeout},
                )
                got = remove_document(conn, dp, actor=actor, reason=reason)
        except OverlapAdmitRefused as exc:
            logger.warning("overlap-admit removal: %s", exc)
            rep.refused_documents.append(dp.doc_id)
            continue
        rep.documents_applied += 1
        rep.claims_removed += got["removed"]
        rep.payload_records_withdrawn += got["withdrawn"]
        rep.pointers_orphaned += got["orphaned"]
        rep.contradict_jobs += got["jobs"]
    return rep
