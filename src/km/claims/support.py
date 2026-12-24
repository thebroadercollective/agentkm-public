"""OI-603 claim-support validator v2 — the deterministic SUPPORT verdict (lane L1, the support core).

Owner rulings R-122-14 ("Is the claim fully supported by text within the chunk? The provided quote and the
character offsets are merely helpful hints") and R-131-12 (a PARTIAL claim is stored ADVISORY with reason
``support_partial``). Design: eval/reports/session-131/a7p/PLAN-r5.txt sections 2-3 (S0-S8, Q1-Q7, Q9).

SUPPORT is separated from SPAN. :func:`validate` answers, field by field, whether the chunk supports the
claim — VALUE (mandatory, span-LOCAL: numeric = whole-token numerals, text = a whole-token run, a
boolean = its asserting phrase), ENTITY (mandatory; local = unit / locality / table header / section
path), POLARITY (``negates`` needs a cue in the unit), and the graded UNIT / SCOPE / COLUMN-BINDING /
table-header fields (PARTIAL). SPAN is then chosen by CODE: a locality unit (sentence / table row / kv line)
holding the VALUE ANCHOR, capped at 600 characters (Q2).

WHICH UNIT (v2.10, OI-1231, owner R-147-136; DESIGN-OI1231-r2 F1-F3, superseding PLAN-r5 Q4 / S3's order). The unit the
model FILED the claim under (the unit(s) its quote stands on: :func:`_locate`) is tried FIRST for the citation; when it
does not hold the value, or does not carry the claim, the chunk-wide search decides as before. The model's filing is a
HINT (R-122-14 stands): it never decides support, its quote is never compared with the claim and never stored. The
VERDICT stays the chunk's: see :func:`validate`.

Pure and deterministic: no DB, no model, no clock, no set-order dependence. Offsets are CHUNK-LOCAL; the
caller maps them with :func:`km.claims.grounding.to_canonical_span`. Every span this module returns is
checked with the UNCHANGED :func:`km.claims.grounding.ground_claim` on the chunk frame before it is
returned — a span that fails it is a CODE DEFECT and raises :class:`SupportSpanError`, never a drop.

The shared contract (BUILD-BRIEFS section 6, owned by lane L1) is this module's public surface:
``VALIDATOR_VERSION``, ``ADVISORY_REASON``, :class:`Verdict`, ``HARD_REASONS``, ``JUDGE_ELIGIBLE``,
:class:`Anchor`, :class:`SupportResult`, :func:`build_view`, :func:`validate`, :func:`lines`,
:func:`revalidate_on_line`.
"""

from __future__ import annotations

import dataclasses
import functools
import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from km.claims import support_lexicon as neglex
from km.claims.grounding import ground_claim
from km.claims.support_folds import (
    CLAUSE_PUNCT,
    DEFAULT_RULES,
    FOLDS_SHA8,
    GOVERN_MIN_LETTERS,
    LATEX_SHA8,
    MARKUP_DROP,
    FoldedText,
    FoldRules,
    NegCueRules,
    WordTokenizer,
    fa_glyph_junk_at,
    fold,
    fold_text,
    script_boundary_on,
    script_boundary_reading,
    script_switch,
)
from km.claims.support_lexicon import NEGLEX_SHA8
from km.common.fa_fold import ARABIC_MN

#: Bump the MINOR whenever a verdict or fold RULE changes (the shas pin the declared tables only).
#: v2.2 (Fable o3l1 r1): decimal-comma forms, boolean paraphrase NO_READING, entity word boundaries, Han runs,
#: CRLF hard wraps, enclosed digits never join.
#: v2.3 (Fable o3l1 r2): a FALSE-class bare truth token flips the claim's polarity; an affirming boolean in a unit
#: carrying ANY negation cue reads PARTIAL(polarity) (the 40-char window is the numeric branch's only); a phrase
#: carrying its own cue asserts its polarity itself; entity inflections from a CLOSED suffix table; a Han value may
#: align across a Latin / Han script change.
#: v2.4 (Fable o3l1 r3): own-cue + outside-cue -> PARTIAL only for an AFFIRMING boolean (a negating claim is satisfied
#: by any cue); a Cyrillic entity ending in а / я / ь / й also matches its stem + a CLOSED replaced-ending table.
#: v2.5 (OI-1081, lane s143-oi1081): a SHORT (< 6 letters) all-Cyrillic entity TOKEN is no longer matched only as an
#: exact word: it also matches as one of its closed-table inflected forms (:func:`_cyr_token_forms`: the noun suffix
#: table, the replaced-ending table, the plural / neuter replaced endings, the adjective endings). Every other token,
#: script and tier is unchanged; a derivation (a token as the prefix of a longer word) still never matches.
#: v2.6 (OI-1081 review fold, D-790; never deployed between): an inflected form's boundaries also refuse a stress mark
#: (U+0300 / U+0301) or a zero-width format character (U+200B-U+200D, U+2060, U+FEFF) beside it (the fold keeps them;
#: m1), and -ов / -ев replace only a ы / и final (no -ов / -ев on an о / е final: метро never reads метров; m2).
#: v2.7 (owner R-147-15 option (c), lane s147-neg): chunks labelled fr / de / it / pt / ar read their language's negation
#: cues (``support_folds.NegCueRules``; the records carry the ``NEG_CUE_VERSION`` suffix) and, for an AFFIRMING claim,
#: count a cue only where it governs the fact (:func:`governing_cues`; the boolean, the numeral window and the judge's
#: post-check). Every other chunk's verdict is unchanged.
#: v2.8 (N3 = pre-reset item C8, D-1664, lane s147-neg): a NEG_HAN character inside an ORDINARY Han word that negates
#: nothing (:data:`NEG_HAN_ORDINARY`: 'very', 'different', 'however', 'future', 'wireless' ...) is no cue, unless a
#: NEGATING word (:data:`NEG_HAN_NEGATING`) also covers it; read by the validator and the judge alike (:func:`neg_cue`).
#: v2.9 (OI-1101, owner R-147-94, lane s147-rufix): the Russian entity check's known gaps. The presence test reads both
#: sides through a STRESS fold (:func:`_unstress`: a stress mark after a Cyrillic letter is deleted); the token tables
#: gain the rarer forms the stored facts showed (:func:`_cyr_token_families`: zero, fleeting, mya, soft_em), and a long
#: token reads them too, beside its 5-char prefix (:func:`_long_token_in`); an INDECLINABLE loanword (:data:`_INDECLINABLE`)
#: takes no table form. Chunks with no Cyrillic token in the entity are unchanged.
#: v2.10 (OI-1231, owner R-147-136, lane s147-oi1231; DESIGN-OI1231-r2 arm E): the CITATION. F1 the unit the model filed
#: the claim under is tried first, the verdict stays the chunk's, one value-side fence (:func:`validate`); F2 the search's
#: tie-break puts a candidate that CONTAINS a filed unit first, then the gap to the located quote (:func:`_rank_key`);
#: F3 whole-token numerals: a digit inside a Latin identifier is no occurrence, and "N.0" / a hyphen-compound member is a
#: LAST-RESORT match of a bare integer (:class:`_Numeral`). Verdicts and spans move in chunks of EVERY language. The stamp's
#: minor is a NUMBER: never compare two stamps as strings ("2.10" sorts before "2.9": :func:`rule_minor`).
#: v2.11 (OI-1239, REVIEW-OI1231-code m-1, lane s147-oi1239; controller D-2279, D-2332): a TOKEN EDGE is read on the RAW
#: text, the fold only matches. F3 (a)'s identifier glue: a digit run is part of an identifier only where the SOURCE glues
#: it to a written letter (nothing between, or a sub- / superscript / identifier mark): a sign the fold expands (U+2116
#: -> "no") or markup it deletes ("{{Gap}}501", "R$100") no longer makes one (:func:`_source_joins`); the quote locator's
#: token-edge test reads the same source join where the fold shows two word characters touching (:func:`_quote_span`). Every text-side numeral reading, the judge's post-check
#: included, goes through :func:`_text_numerals`; a value's numerals read the fold as before. Folds unchanged.
#: v2.12 (OI-1249, lane s147-oi1249; controller D-2362, D-2391; REVIEW-OI1239-code m-a / m-b / m-h): NUMBERING is no
#: negation cue. U+2116 NUMERO SIGN and an ordinal indicator ("N\u00ba") fold to "no", which the default reader read as a
#: cue: "\u2116 5" lowered an affirming fact to PARTIAL(polarity). A cue is numbering (:func:`numbering_cue`) where a
#: letter of it is a SIGN in the source (T1), where a "no" is followed by "." and a digit / a cell pipe, or ends the unit
#: before a digit (T2, the judge's l4_cues rule, now read by the validator too), and where a "No" written with a capital
#: inside a sentence stands before a number (T3). The validator and the judge's post-check read ONE reader
#: (:func:`read_cues`); at a unit boundary the judge's line can read a cue the validator's merged region does not, never
#: the reverse (REVIEW-OI1249-code m-5). Also folded (m-a / m-b): an ordinal indicator is a sign for the identifier
#: glue, and an identifier's extent stops where the source parts it. Folds unchanged. REVIEW-OI1249-code m-1 / m-2 (same
#: minor, before any v2.12 record): the identifier walk is linear; a list item's marker opens T3's sentence.
#: v2.13 (OI-1255 / OI-1256, lane s147-v213; controller D-2428; REVIEW-OI1255-1256-r0): two NEGATION reader moves. (1) The
#: negation LEXICON's grammatical tier (``support_lexicon``, chosen by the chunk's OWN label: es / en / ru / zh / mixed)
#: SATISFIES a negating fact's polarity on a unit where no cue is read (:func:`lexical_negation`, in :func:`_read` and the
#: judge's post-check; satisfy-only: never against an affirming fact, never on the chunk-wide boolean read; a hit that is
#: only a word of the entity is not admitted); the result names the entry (``polarity_by``). The lexical tier's code is
#: in, behind the own-value rule (the review's arm GX), with EMPTY tables: switching it on is its own minor, never a
#: lever. (2) A pt 'no' that is the contraction em + o is no cue (:func:`pt_contraction`, the pt rule set only). The stamp
#: carries the lexicon's sha (``+neglex-``): a table edit moves the stamp. Folds unchanged. REVIEW-V213-code m-1: on
#: negating facts satisfy-only holds per READING, not per stage: a lexicon-satisfied reading on the emitter stores the fact
#: and so pre-empts the sibling retry (the stage retries only when the emitter stores nothing), which can move a citation
#: from a sibling to the emitter (2 records at the same level with the G table; none lowered). m-2: a rule-(ii) record names
#: the evidence side's lexicon entry too.
#: v2.14 (OI-1341, lane s147-claimfix; controller D-3692): under the pt rule set a NEGATING fact with no cue on its unit is
#: satisfied by a capital "NO" that opens its OWN VALUE ("NO LINK", a table's state word; :func:`_pt_capital_no`), which
#: v2.13's contraction rule had stopped reading. Satisfy-only, inside :func:`lexical_negation`, so the validator and the
#: judge's post-check read it alike; every affirming fact and every other rule set reads as before. Folds and lexicon
#: tables unchanged.
#: v2.15 (OI-1255, OI-1291 (b); owner R-147-325; lane s147-denials2): A DENIAL WITH NO WORD LIKE "NOT" CAN BE KEPT AS
#: UNCONFIRMED (:data:`DENIAL_RULE`; ``[extraction].unworded_denials``, km.claims.extract). Every reading above is unchanged
#: and decides first; a denying fact it refuses ONLY because no negation is read is read once more with that test set apart
#: (``validate(..., unworded=True)``) or taken from the residual judge's yes on a line (:func:`line_reading`), and stored
#: PARTIAL through :func:`demote`, never confirmed. No word list, every language alike. WHAT CODE CANNOT TELL: a denial in
#: other words from a statement the model turned round, when the value stands on the text; only a reader of the meaning
#: (the judge) can. Folds and lexicon tables unchanged.
VALIDATOR_VERSION: str = f"support-v2.15+folds-{FOLDS_SHA8}+latex-{LATEX_SHA8}+neglex-{NEGLEX_SHA8}"
#: R-131-12 — the advisory reason a stored PARTIAL claim carries.
ADVISORY_REASON = "support_partial"


class Verdict(StrEnum):
    SUPPORTED = "SUPPORTED"
    PARTIAL = "PARTIAL"
    UNSUPPORTED = "UNSUPPORTED"
    NO_READING = "NO_READING"


#: Deterministic UNSUPPORTED reasons the residual judge may NEVER overturn (S9).
HARD_REASONS: frozenset[str] = frozenset({"value_numeric", "value_boolean", "entity", "polarity"})
#: NO_READING reasons (a text value the whole-token rule could not place) — judge-eligible.
NO_READING_REASONS: frozenset[str] = frozenset(
    {"value_text", "value_text_truncated", "value_boolean_paraphrase"}
)
#: (verdict, reason) pairs the residual judge may upgrade; ``None`` = any reason of that verdict.
JUDGE_ELIGIBLE: frozenset[tuple[Verdict, str | None]] = frozenset(
    {(Verdict.PARTIAL, None)} | {(Verdict.NO_READING, r) for r in NO_READING_REASONS}
)
#: The PARTIAL "missing" vocabulary (a claim may miss several).
PARTIAL_MISSING: frozenset[str] = frozenset(
    {"attribute", "polarity", "unit", "scope", "table_header_missing", "column_binding"}
)
#: v2.10 (OI-1231, F1): the fields read AT THE VALUE. A filed unit that misses one of them does not cite the claim when the
#: search reads it SUPPORTED on another unit (rule (i)) ...
VALUE_SIDE_MISSING: frozenset[str] = frozenset({"unit", "polarity", "column_binding"})
#: ... and the CONTEXT of the value, which may stand elsewhere in the chunk (rule (ii)).
CONTEXT_MISSING: frozenset[str] = PARTIAL_MISSING - VALUE_SIDE_MISSING
#: Anchor roles, in the order anchors are emitted.
ANCHOR_ROLES: tuple[str, ...] = ("value", "entity", "unit", "scope", "header", "row_label", "cue")
#: Q2 — the span cap (characters) for a prose unit / a table row.
SPAN_CAP = 600
#: A value may straddle up to MAX_MERGE + 1 consecutive units (sentence cuts / hard-wrap breaks).
MAX_MERGE = 3
#: Polarity (NUMERIC values only): an affirming claim with a negation cue this many folded characters before a
#: value numeral reads PARTIAL(polarity). A boolean reads PARTIAL(polarity) on ANY cue in its unit (v2.3).
NEG_CUE_WINDOW = 40

# ------------------------------------------------------------------- the two-view matcher (fa rules only)
#: Ruling R-142-49 effect 3 (plan lane C2b, lane fa-matcher): the SECOND view of a chunk whose rules have one
#: (``FoldRules.joined_view``: the fa rules only). The first view is the production fa view (the half-space folds to
#: a space, so « می‌خواهد » is two tokens); when it places a TEXT value nowhere in the chunk, the value is tried in
#: the second view, where the half-space and the bidi marks / controls are DELETED, so a value written solid where
#: the source writes the half-space (or the reverse) is placed. A REAL space is never joined. The span and every field
#: test but the entity's stay on the first view; the second view is read for the value anchor (only when the first
#: view places the value nowhere) and for the entity (whenever the first view finds the entity nowhere in the chunk or
#: its section path, whichever view placed the value: ``_joined_entity``).
#: Ruling R-142-82 (the length floor of the joined view): the joined value must carry at least this many WORD
#: characters (``\w``, counted on the value AFTER the joined-view fold; spaces and punctuation do not count).
#: PROVISIONAL until the value is ruled (decisions D-12, FM-D1): 7 is what the revised TC-FA-2 card's registered rule
#: gave before FOLD-2 (eval/reports/session-142/lanes/fa-matcher/TC-FA-2-v3-CARD.txt), decided by one synthetic trap;
#: since FM-D2 the registered rule selects no floor, because its bar (iv) counts planted marks that FM-D2 makes matches
#: (the lane's FOLD-2.txt). The lane's tests derive from this constant, so a ruled value is a one-constant change.
FA_JOIN_MIN_CHARS: int = 7


class SupportSpanError(RuntimeError):
    """A span the validator chose does not ground on the chunk frame — a code defect, never a drop."""


@dataclass(frozen=True)
class Anchor:
    """A chunk-local evidence location. ``role`` is one of :data:`ANCHOR_ROLES`."""

    role: str
    cs: int
    ce: int


@dataclass(frozen=True)
class Evidence:
    """v2.10 (F5): where the verdict was read when it is not the cited unit's own: the search's unit, with its WHOLE
    anchor list (chunk-local). Never part of :attr:`SupportResult.anchors`."""

    span: tuple[int, int]
    anchors: tuple[Anchor, ...]


@dataclass(frozen=True)
class SupportResult:
    """One support verdict. ``span`` (chunk-local) is set iff the verdict is stored-capable
    (SUPPORTED / PARTIAL); a stored-capable verdict ALWAYS carries exactly one ``value`` anchor.

    v2.10 (OI-1231, F5), the ORIGIN of anchor and verdict:

    * ``anchor_by``: ``filed`` (F1: the unit the model filed the claim under) | ``search`` (the chunk-wide search; also
      every result that stores nothing) | ``judge_line`` (the residual judge's line) | ``sibling`` (re-attributed to a
      co-presented chunk; set by the extract stage);
    * ``filed``: the located filed unit(s), one chunk-local ``(start, end)``, or None (no hint, or not located);
    * ``filed_holds_value``: whether a candidate of the value lies on them (None when ``filed`` is None);
    * ``filed_verdict`` / ``filed_missing``: the filed unit's OWN reading, None / () when it does not hold the value;
    * ``verdict_by``: ``cite`` (the cited unit's own verdict) | ``chunk`` (rule (ii): the cited unit lacks context and the
      search reads SUPPORTED on ``evidence``) | ``judge``.

    v2.13 (OI-1255, D-2428): ``polarity_by`` names the NEGATION LEXICON entry that satisfied a negating fact's polarity
    on a unit where no cue was read (``<tier>:<lang>:<entry>``, :func:`lexical_negation`); None for every other result,
    so a re-validation, a precision read and an undo find exactly these records (CLM.19)."""

    verdict: Verdict
    reason: str
    missing: tuple[str, ...]
    span: tuple[int, int] | None
    anchors: tuple[Anchor, ...]
    tier: str
    n_cand: int
    rule: str = VALIDATOR_VERSION
    anchor_by: str = "search"
    filed: tuple[int, int] | None = None
    filed_holds_value: bool | None = None
    filed_verdict: Verdict | None = None
    filed_missing: tuple[str, ...] = ()
    verdict_by: str = "cite"
    evidence: Evidence | None = None
    polarity_by: str | None = None
    #: W1-7 / OI-1132 (owner R-147-149; DESIGN-W17-SAFE-r1 S3, 2.2): set ONLY on a result the SAFE FORM recovered
    #: (:func:`demote`, its one constructor): ``{rule, verdict, verdict_by, missing, today, judge_today}``. Such a result
    #: is never judge-eligible; :meth:`to_record` writes the key only when it is set (the ``evidence`` pattern: every
    #: other record is byte for byte today's). Not hashed (a mapping).
    boundary: Mapping[str, Any] | None = field(default=None, hash=False)

    @property
    def stored(self) -> bool:
        """SUPPORTED or PARTIAL (the dispositions are the caller's; this is the verdict class)."""
        return self.verdict in (Verdict.SUPPORTED, Verdict.PARTIAL)

    @property
    def judge_eligible(self) -> bool:
        if self.boundary is not None:  # W1-7 S3: a recovered result is never handed to the judge
            return False
        return (self.verdict, None) in JUDGE_ELIGIBLE or (
            self.verdict,
            self.reason,
        ) in JUDGE_ELIGIBLE

    @property
    def value_anchor(self) -> Anchor | None:
        return next((a for a in self.anchors if a.role == "value"), None)

    def to_record(self) -> dict:
        """A deterministic JSON-able record (for ``claims.support`` / ``claimcapture.v2``); ``evidence`` is present
        only with ``verdict_by`` = "chunk", ``polarity_by`` only when a lexicon entry satisfied the polarity (v2.13)."""
        rec = {
            "rule": self.rule,
            "verdict": str(self.verdict),
            "reason": self.reason,
            "missing": list(self.missing),
            "span": list(self.span) if self.span is not None else None,
            "anchors": [[a.role, a.cs, a.ce] for a in self.anchors],
            "tier": self.tier,
            "n_cand": self.n_cand,
            "anchor_by": self.anchor_by,
            "filed": list(self.filed) if self.filed is not None else None,
            "filed_holds_value": self.filed_holds_value,
            "filed_verdict": str(self.filed_verdict) if self.filed_verdict is not None else None,
            "filed_missing": list(self.filed_missing),
            "verdict_by": self.verdict_by,
        }
        if self.evidence is not None:
            rec["evidence"] = {
                "span": list(self.evidence.span),
                "anchors": [[a.role, a.cs, a.ce] for a in self.evidence.anchors],
            }
        if self.polarity_by is not None:
            rec["polarity_by"] = self.polarity_by
        if self.boundary is not None:
            rec[BOUNDARY_KEY] = dict(self.boundary)
        return rec


# ------------------------------------------------------------------ W1-7 / OI-1132: the SAFE FORM's recovered result
#: Owner ruling R-147-149 (DESIGN-W17-SAFE-r1 S1 - S8): a claim today's decision refuses, emitted by a chunk read under
#: the fa rules, is read ONCE more on the same chunk under the script boundary rule R-FA-SB
#: (``support_folds.FA_SB_RULES``), by this validator alone; what then fits is stored PARTIAL, always (advisory reasons
#: ``support_partial`` + ``fa_script_boundary``, never judge-eligible, never confirmed). :func:`demote` is the ONE
#: constructor of such a result and cannot return SUPPORTED; :func:`check_boundary_record` is the mint's guard.
BOUNDARY_KEY = "boundary"
#: The record's ``boundary.rule`` (the W1-7 kit's ``safe_form.RESCUE_RULE``, the table A1 compares against).
BOUNDARY_RULE = "fa-script-boundary-safe-1"
#: The reason a recovered record carries (DESIGN-W17-SAFE-r1 C-3; PARTIAL_MISSING is not extended).
BOUNDARY_REASON = "script_boundary"
#: The advisory reason resolve's mint adds beside ``support_partial`` for a record carrying :data:`BOUNDARY_KEY`.
BOUNDARY_ADVISORY_REASON = "fa_script_boundary"
#: v2.15 (OI-1255, owner R-147-325): the SECOND rule that recovers a refused fact, a denial with no word like "not" on its
#: text. It stores the same record under the same key (:data:`BOUNDARY_KEY`, told apart by ``boundary.rule``), so every
#: reader of a recovered fact treats it alike: advisory, no sighting, keeps no confirmed fact out, no page overview, no
#: vote for a property name (migration 0100's index holds the key).
DENIAL_RULE = "unworded-denial-1"
#: The record's ``reason`` and the advisory reason the mint adds beside ``support_partial``.
DENIAL_REASON = "unworded_denial"
#: ``boundary.rule`` -> the advisory reason of its facts (the mint; an unknown rule is a code defect).
RECOVERY_ADVISORY_REASONS: Mapping[str, str] = {
    BOUNDARY_RULE: BOUNDARY_ADVISORY_REASON,
    DENIAL_RULE: DENIAL_REASON,
}
#: The ledger class the extract commit writes once per run that recovered a fact (km.common.degradations.registry), read
#: by the class's own probe (km.common.degradations.probes.fa_script_boundary) to find the documents whose facts it
#: checks against the safe form's contract.
BOUNDARY_DEGRADATION_CLASS = "claims.fa_script_boundary"


class BoundaryRecordError(RuntimeError):
    """A support record carrying the safe form's ``boundary`` key that breaks its contract (a verdict other than
    PARTIAL, or a judge record that acted): a CODE DEFECT, raised by resolve's mint so the stage rolls back; never a
    drop and never stored (DESIGN-W17-SAFE-r1 2.5)."""


def demote(
    second: SupportResult,
    today: SupportResult,
    judge_today: str | None,
    *,
    rule: str = BOUNDARY_RULE,
    reason: str = BOUNDARY_REASON,
) -> SupportResult:
    """S3 / S4: the safe form's second reading (stored-capable, under R-FA-SB) as the PARTIAL result that is stored.
    Span, anchors, tier, filing and anchor origin are the second reading's; the verdict is PARTIAL, the reason
    :data:`BOUNDARY_REASON`. S4: a SUPPORTED read by the chunk on another line (``verdict_by`` = "chunk", v2.10 rule
    (ii)) is stored as the FILED line's own reading (``missing`` = ``filed_missing``, no ``evidence``), since a record
    pairs "chunk" only with SUPPORTED. ``judge_today``: the judge's answer word on today's question, or None
    (DESIGN-W17-SAFE-r1 C-8; information, read by no module under src/km). v2.15: ``rule`` / ``reason`` name the unworded
    denial's reading (:data:`DENIAL_RULE`)."""
    if not second.stored:
        raise ValueError("demote: the second reading stores nothing")
    missing = second.filed_missing if second.verdict_by == "chunk" else second.missing
    out = dataclasses.replace(
        second,
        verdict=Verdict.PARTIAL,
        reason=reason,
        missing=tuple(missing),
        verdict_by="cite",
        evidence=None,
        boundary={
            "rule": rule,
            "verdict": str(second.verdict),
            "verdict_by": second.verdict_by,
            "missing": list(second.missing),
            "today": [str(today.verdict), today.reason],
            "judge_today": judge_today,
        },
    )
    # by construction (the verdict is set above and a boundary result is never judge-eligible); kept as the guard
    if out.verdict is not Verdict.PARTIAL or out.judge_eligible:
        raise BoundaryRecordError("demote: not a PARTIAL, non-judge-eligible record")
    return out


def check_boundary_record(rec: Mapping[str, Any] | None) -> bool:
    """The MINT GUARD (DESIGN-W17-SAFE-r1 2.5): True when ``rec`` carries :data:`BOUNDARY_KEY` (keyed on the key alone),
    False when it does not; RAISES :class:`BoundaryRecordError` when it carries the key with a verdict other than PARTIAL
    or with a judge record that acted (neither can be built by :func:`demote` and extract's decision)."""
    if not isinstance(rec, Mapping) or rec.get(BOUNDARY_KEY) is None:
        return False
    if rec.get("verdict") != str(Verdict.PARTIAL):
        raise BoundaryRecordError(
            f"a boundary record with verdict {rec.get('verdict')!r} (only PARTIAL is built)"
        )
    judge = rec.get("judge")
    if isinstance(judge, Mapping) and judge.get("acted"):
        raise BoundaryRecordError(
            "a boundary record whose judge acted (the safe form makes no judge call)"
        )
    return True


def recovery_advisory_reason(rec: Mapping[str, Any] | None) -> str | None:
    """The mint's own advisory element for a recovered record that passed :func:`check_boundary_record`, by its rule
    (:data:`RECOVERY_ADVISORY_REASONS`; an unknown rule raises); None for every other record."""
    if rec is None or not check_boundary_record(rec):
        return None
    return RECOVERY_ADVISORY_REASONS[rec[BOUNDARY_KEY]["rule"]]


_STAMP_MINOR = re.compile(r"support-v2\.(\d+)(?:\+|$)")


def rule_minor(stamp: object) -> int | None:
    """The MINOR of a ``support-v2.<minor>`` rule stamp as a number (a per-language suffix is allowed), or None for any
    other string. Two stamps are ordered by this, never as strings."""
    m = _STAMP_MINOR.match(stamp) if isinstance(stamp, str) else None
    return int(m.group(1)) if m else None


# ------------------------------------------------------------------------------------- numerals
_NUMTOK = re.compile(r"\d+(?: \d{3}(?!\d))*(?:[.,]\d+)*")


def _forms(tok: str, comma_thousands_only: bool = True) -> frozenset[str]:
    """Equivalent spellings of one numeral token. A comma is a decimal point (``1,5`` = ``1.5``); it is a
    THOUSANDS separator (``5,100`` = ``5100``) only when every comma group is exactly three digits — so a
    decimal comma never equals another integer (``1,5`` is never ``15``; Fable o3l1 r1 MAJOR-1)."""
    t = tok.replace(" ", "")
    out = {t, t.replace(",", ".")}
    if not comma_thousands_only or re.fullmatch(r"\d{1,3}(?:,\d{3})+", t):
        out.add(t.replace(",", ""))
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", t):
        out.add(t.replace(".", ""))
    out |= {x.rstrip("0").rstrip(".") if "." in x else x for x in list(out)}
    return frozenset(out)


#: v2.10 (OI-1231, F3 (a)): the characters that make a digit run part of a Latin identifier when they stand directly
#: before it (after the fold). Every other script is unchanged. v2.11 (OI-1239): only where the SOURCE joins them
#: (:func:`_source_joins`).
@functools.lru_cache(maxsize=8192)
def _latin(c: str) -> bool:
    return c == "_" or (c.isalpha() and unicodedata.name(c, "").startswith("LATIN"))


def _identifier_prefix(s: str, at: int, parted: frozenset[int] = frozenset()) -> str:
    """The run of Latin letters / ``_`` / digits ending directly before ``at``: the identifier a numeral at ``at`` is
    glued into (``e2e``, ``i32``, ``user1``, ``sha256``); "" when the character before is no Latin letter or ``_``.
    ``parted`` (v2.11, OI-1239): the folded offsets where the SOURCE parts the two characters the fold shows side by
    side (:func:`_fold_only_glue`); the run never reaches back across one."""
    if at <= 0 or at in parted or not _latin(s[at - 1]):
        return ""
    i = at
    while i > 0 and (_latin(s[i - 1]) or s[i - 1].isdigit()):
        i -= 1
        if i in parted:
            break
    return s[i:at]


#: v2.11 (OI-1239): a sub- / superscript or identifier MARK may stand in the SOURCE between two characters the fold shows
#: side by side and still join them ("r_1", "r_{1}", "x^{2}", "CO$_2$", "\mathrm{CO}_{2}", "foo_bar"), with nothing around it
#: but markup the fold deletes.
_GLUE_MARKS = frozenset("_^")
_GLUE_MARKUP = frozenset(MARKUP_DROP + "\\")
#: a digit directly after a letter or "_" in the FOLD (the only places an identifier prefix is read)
_LETTER_DIGIT = re.compile(r"(?<=[^\W\d])\d")
#: REVIEW-OI1239-code m-a: a SUPERSCRIPT letter is a sign the fold expands, as U+2116 is: the ordinal indicators U+00BA /
#: U+00AA ("N\u00ba5", "n\u00ba 5" = numero 5 in es / pt / it) fold to "o" / "a" by their <super> compatibility mapping.
_SIGN_LETTER = "<super>"


def _noise(src: str, p: int) -> bool:
    """v2.11 (OI-1239): a source character the fold deletes INSIDE writing, which parts nothing: a combining mark, a format
    character (a soft hyphen; the half-space where the fa view deletes it), the tatweel, fa glyph junk (OI-1037). Read
    only between two characters the fold shows side by side, where every source character is one the fold deleted, so
    the chunk's rules need not be asked (a view that keeps the character shows it)."""
    c = src[p]
    return (
        unicodedata.category(c) in ("Mn", "Me", "Cf") or c == "\u0640" or fa_glyph_junk_at(src, p)
    )


def _source_joins(ft: FoldedText, k: int) -> bool:
    """v2.11 (OI-1239; REVIEW-OI1231-code m-1; D-2279): whether the SOURCE joins the folded characters ``k - 1`` and ``k``,
    which the fold shows side by side. The fold only MATCHES; this token edge is read on the source:

    (o) one source character holds both (an expansion: U+33A1 -> "m2", a ligature): joined;
    (i) character ``k - 1`` is WRITTEN in the source: the source character it starts at is a letter, a digit or ``_`` (a
        mark the fold absorbs after it does not count), or it is a LaTeX macro's spelling of it. A sign the fold expands
        into letters is not: U+2116 NUMERO SIGN -> "no", U+20A8 -> "rs", U+2122 -> "tm", a Roman numeral; it parts;
    (ii) between the two, the source holds nothing but noise (:func:`_noise`), or a mark (:data:`_GLUE_MARKS`) with
        nothing but markup and noise around it. Anything else the fold deleted parts them: a currency sign ("R$100"), a
        template mark's braces ("{{Gap}}501"), emphasis ("**Note**1"), "#5", a LaTeX argument's brace, a link's tail."""
    ps, pe, ks = ft.src_start[k - 1], ft.src_end[k - 1], ft.src_start[k]
    if ks < pe:
        return True
    head = ft.source[ps]
    if not (
        (head.isalpha() and not unicodedata.decomposition(head).startswith(_SIGN_LETTER))
        or head.isdigit()
        or head == "_"
        or (head == "\\" and pe - ps > 1)
    ):
        return False
    gap = {ft.source[p] for p in range(pe, ks) if not _noise(ft.source, p)}
    return not gap or (not _GLUE_MARKS.isdisjoint(gap) and _GLUE_MARKUP.issuperset(gap))


def _fold_only_glue(ft: FoldedText) -> frozenset[int]:
    """v2.11 (OI-1239): the folded offsets where only the FOLD glues an identifier: walking back from each digit run the
    fold shows glued to a Latin letter (or ``_``), the first place the SOURCE parts two neighbours of the identifier run
    (:func:`_source_joins`). At the digit run's start: no identifier prefix there (F3 (a)); further back: the prefix
    stops there (REVIEW-OI1239-code m-b: "{{Gap}}A320" is the identifier "a" + 320, never "gapa")."""
    t = ft.text
    out: set[int] = set()
    # REVIEW-OI1249-code m-1: the walk from an earlier digit run of the same identifier already read every edge from its
    # start down, so a walk stops there (linear in the run's length; the result is unchanged)
    low = 0
    for m in _LETTER_DIGIT.finditer(t):
        k = m.start()
        if not _latin(t[k - 1]):
            continue
        top = k
        while k > low and (_latin(t[k - 1]) or t[k - 1].isdigit()):
            if not _source_joins(ft, k):
                out.add(k)
                break
            k -= 1
        low = top
    return frozenset(out)


def _as_source(folded: str) -> FoldedText:
    """A folded string as ITS OWN source (every character maps to itself): the reading of a caller that holds the folded
    string alone, which is v2.10's reading (the fold's glue stands)."""
    n = len(folded)
    return FoldedText(folded, folded, tuple(range(n)), tuple(range(1, n + 1)))


def _hyphen_members(s: str, a: int, b: int) -> tuple[str | None, str | None]:
    """The neighbours of the numeral ``s[a:b]`` in a hyphen compound (``15-24``, ``covid-19``, ``5-year``): the run of
    letters / digits before a ``-`` directly in front of it and the run after a ``-`` directly behind it; None on a side
    that is not hyphen-joined."""
    left = right = None
    if a >= 2 and s[a - 1] == "-" and s[a - 2].isalnum():
        i = a - 1
        while i > 0 and s[i - 1].isalnum():
            i -= 1
        left = s[i : a - 1]
    if b + 1 < len(s) and s[b] == "-" and s[b + 1].isalnum():
        j = b + 1
        while j < len(s) and s[j].isalnum():
            j += 1
        right = s[b + 1 : j]
    return left, right


_ZERO_DECIMAL = re.compile(r"\d+[.,]0+")
_BARE_INTEGER = re.compile(r"\d+(?: \d{3})*|\d{1,3}(?:,\d{3})+")


@dataclass(frozen=True)
class _Numeral:
    """One numeral token of a folded string and how it stands there (v2.10, F3). The ONE numeral match of the validator
    and the judge's post-check is :meth:`matches` / :func:`_hits`; nothing else intersects two ``forms`` sets."""

    s: int
    e: int
    forms: frozenset[str]
    #: the identifier a PURE-INTEGER token is glued into ("" for a dotted / comma numeral, whose label was glued on)
    prefix: str = ""
    zero_decimal: bool = False  # "4.0"
    bare_integer: bool = False  # "4", "5 100", "5,100"
    left: str | None = None  # the hyphen-compound neighbours
    right: str | None = None

    def matches(self, value: _Numeral) -> bool:
        """Whether this token of the TEXT is an occurrence of ``value``: an equal spelling, and a digit run inside an
        identifier only where the value spells the same identifier prefix."""
        return bool(value.forms & self.forms) and (not self.prefix or self.prefix == value.prefix)

    def last_resort(self, value: _Numeral) -> bool:
        """F3 (b): an occurrence of a BARE INTEGER that is written "N.0", or is one member of a hyphen compound the value
        does not spell (on every side where the text is hyphen-joined the value must carry the EQUAL neighbour). Still an
        occurrence, ranked below a clean one; never refused."""
        if not value.bare_integer:
            return False
        if self.zero_decimal:
            return True
        if self.left is None and self.right is None:
            return False
        return (self.left is not None and self.left != value.left) or (
            self.right is not None and self.right != value.right
        )


@functools.lru_cache(maxsize=8192)
def _read_numerals(
    s: str, rules: FoldRules, grouped_parts: bool, unglued: frozenset[int] = frozenset()
) -> tuple[_Numeral, ...]:
    """The numeral tokens of a folded string. ``grouped_parts`` (a text, never a value): a space-grouped token
    (``5 100``) also yields its parts' forms, so it never hides a separate number. v2.10 (F3 (a)): a glued integer joined
    to following three-digit groups (``lj3 260``) is SPLIT: the groups after the first are numerals of their own.
    v2.11 (OI-1239): ``unglued`` = the folded offsets where the source parts an identifier the fold glues
    (:func:`_fold_only_glue`): at a token's start no identifier prefix (so no split either); further back the prefix stops
    there. A TEXT is read by :func:`_text_numerals`."""
    ct = rules.comma_thousands_only
    out: list[_Numeral] = []
    pos = 0
    while (m := _NUMTOK.search(s, pos)) is not None:
        a, b, tok = m.start(), m.end(), m.group(0)
        prefix = _identifier_prefix(s, a, unglued) if tok.replace(" ", "").isdigit() else ""
        if prefix and " " in tok:
            tok = tok[: tok.index(" ")]
            b = a + len(tok)
        forms = set(_forms(tok, ct))
        if grouped_parts and " " in tok:
            for part in tok.split(" "):
                forms |= _forms(part, ct)
        left, right = _hyphen_members(s, a, b)
        out.append(
            _Numeral(
                a,
                b,
                frozenset(forms),
                prefix,
                bool(_ZERO_DECIMAL.fullmatch(tok)),
                bool(_BARE_INTEGER.fullmatch(tok)),
                left,
                right,
            )
        )
        pos = b
    return tuple(out)


def _text_numerals(ft: FoldedText, rules: FoldRules) -> tuple[_Numeral, ...]:
    """The numerals of a TEXT region (v2.11, OI-1239): MATCHED on the fold, an identifier's glue READ ON THE SOURCE
    (:func:`_source_joins`). Every text-side numeral reading of the validator and the judge's post-check goes through
    here; a VALUE's numerals are :func:`_value_numerals` (the fold alone, as before)."""
    return _read_numerals(ft.text, rules, True, _fold_only_glue(ft))


def _hits(value: _Numeral, text: tuple[_Numeral, ...]) -> list[_Numeral]:
    """The occurrences of one value numeral among a text's numerals, in text order: the module's ONE numeral matcher
    (the value anchor, the rank's last-resort term, the polarity window, the column finder, :func:`governing_cues` and
    the judge's post-check)."""
    return [h for h in text if h.matches(value)]


def numerals(
    folded: str, rules: FoldRules = DEFAULT_RULES
) -> list[tuple[int, int, frozenset[str]]]:
    """Whole numeral tokens of a FOLDED string: ``(start, end, forms)`` (the spelling only; whether one is an occurrence
    of a value is :func:`_hits`)."""
    return [(n.s, n.e, n.forms) for n in _read_numerals(folded, rules, True)]


def value_numerals(value_raw: str, rules: FoldRules = DEFAULT_RULES) -> list[frozenset[str]]:
    return [n.forms for n in _value_numerals(value_raw, rules)]


def _value_numerals(value_raw: str, rules: FoldRules) -> tuple[_Numeral, ...]:
    """A VALUE's numerals: its fold (:func:`fold`), an identifier's extent read on its own source as a text's is
    (REVIEW-OI1239-code m-b: the value "\u2116A320" spells the identifier "a" + 320, as the text "\u2116A320" does)."""
    ft = fold_text(value_raw or "", rules=rules)
    t = ft.text
    s = t.strip(" .,;:")
    lead = len(t) - len(t.lstrip(" .,;:"))
    cut = frozenset(k - lead for k in _fold_only_glue(ft) if lead < k <= lead + len(s))
    return _read_numerals(s, rules, False, cut)


def _is_han(c: str) -> bool:
    return "一" <= c <= "鿿" or "㐀" <= c <= "䶿"


# ------------------------------------------------------------------------------- locality units
@dataclass(frozen=True)
class Unit:
    """A locality unit: a sentence, a kv line or a table row (chunk-local ``[s, e)``)."""

    s: int
    e: int
    ps: int  # paragraph / table block start
    pe: int
    kind: str  # "sentence" | "kv_line" | "table_row"
    header_ok: bool = True  # a table block with a header + separator row
    cells: tuple[tuple[int, int], ...] = ()
    header_cells: tuple[tuple[int, int], ...] = ()

    @property
    def table(self) -> bool:
        return self.kind == "table_row"


_SEP_ROW = re.compile(r"^\s*\|?[\s:|-]+\|?\s*$")
_SENT_END = re.compile(r"(?<=[.!?;])\s+|(?<=[。！？；])")
_KV_LINE = re.compile(r"^\s*[\"']?[\w.\-]+[\"']?\s*[:=]\s*\S")


def _is_table_line(ln: str) -> bool:
    return ln.strip().startswith("|") or ln.count("|") >= 2


def _cells(text: str, s: int, e: int) -> tuple[tuple[int, int], ...]:
    line = text[s:e]
    pos = [i for i, c in enumerate(line) if c == "|"]
    bounds = (
        ([-1] if not line.lstrip().startswith("|") else [])
        + pos
        + ([len(line)] if not line.rstrip().endswith("|") else [])
    )
    return tuple((s + a + 1, s + b) for a, b in zip(bounds, bounds[1:], strict=False))


def _units(text: str) -> tuple[Unit, ...]:
    lines = []
    off = 0
    for ln in text.split("\n"):
        lines.append((off, off + len(ln), ln))
        off += len(ln) + 1
    res: list[Unit] = []
    i = 0
    while i < len(lines):
        s, e, ln = lines[i]
        if not ln.strip():
            i += 1
            continue
        if _is_table_line(ln):
            j = i
            while j < len(lines) and _is_table_line(lines[j][2]):
                j += 1
            block = lines[i:j]
            ps, pe = block[0][0], block[-1][1]
            header_ok = len(block) >= 2 and bool(_SEP_ROW.match(block[1][2]))
            hdr = _cells(text, block[0][0], block[0][1]) if header_ok else ()
            for bs, be, bl in block:
                if _SEP_ROW.match(bl):
                    continue
                res.append(Unit(bs, be, ps, pe, "table_row", header_ok, _cells(text, bs, be), hdr))
            i = j
            continue
        j = i
        while j < len(lines) and lines[j][2].strip() and not _is_table_line(lines[j][2]):
            j += 1
        ps, pe = lines[i][0], lines[j - 1][1]
        for ls, le, ll in lines[i:j]:
            kind = "kv_line" if _KV_LINE.match(ll) else "sentence"
            cur = ls
            for m in _SENT_END.finditer(ll):
                cut = ls + m.end()
                if cut > cur:
                    res.append(Unit(cur, cut, ps, pe, kind))
                cur = cut
            if le > cur:
                res.append(Unit(cur, le, ps, pe, kind))
        i = j
    return tuple(res)


# ------------------------------------------------------------------------------------- the view
@dataclass(frozen=True)
class SupportView:
    """The once-per-chunk comparison view: folded chunk + locality units + section path."""

    text: str
    section: str  # folded section path
    folded: FoldedText
    units: tuple[Unit, ...]
    ufold: tuple[FoldedText, ...]
    blocks: tuple[tuple[int, int], ...]
    bfold: Mapping[tuple[int, int], str]
    rules: FoldRules = field(default=DEFAULT_RULES)
    #: the section path as given (unfolded): read only by the joined view's entity test (fa rules only)
    section_src: str = ""
    #: v2.13 (OI-1255): the NEGATION LEXICON languages of the chunk's own label (:func:`build_view`'s ``lexicon_label``;
    #: ``support_lexicon.lexicon_languages``), read only by :func:`lexical_negation`; () reads no lexicon
    lex: tuple[str, ...] = ()

    def sub(self, s: int, e: int) -> FoldedText:
        return fold_text(self.text[s:e], rules=self.rules)

    def locality(self, k: int, j: int) -> str:
        """The unit's block plus the PREVIOUS block (a heading / lead-in line, or a hard-wrap blank
        line that split one paragraph)."""
        u = self.units[k]
        bi = self.blocks.index((u.ps, u.pe))
        last = self.units[k + j]
        bj = self.blocks.index((last.ps, last.pe))
        return " ".join(self.bfold[b] for b in self.blocks[max(0, bi - 1) : bj + 1])


def build_view(
    chunk_text: str,
    section_path: str,
    *,
    _rules: FoldRules = DEFAULT_RULES,
    lexicon_label: object = None,
) -> SupportView:
    """Build the comparison view of one chunk (call once per chunk).

    v2.13 (OI-1255, D-2428): ``lexicon_label`` is the chunk's OWN language label (never a sibling retry's label): it
    selects the negation lexicon a negating fact may be satisfied by (:func:`lexical_negation`). The fold rules cannot
    select it (en / es / ru / zh / mixed all read ``DEFAULT_RULES``). None (the default) reads no lexicon: the stage passes
    the label (``km.claims.extract._SupportCtx.view``), and so does the replay (scripts/oi603/entity_replay.py)."""
    units = _units(chunk_text)
    blocks = tuple(sorted({(u.ps, u.pe) for u in units}))
    return SupportView(
        text=chunk_text,
        section=fold(section_path or "", rules=_rules),
        folded=fold_text(chunk_text, rules=_rules),
        units=units,
        ufold=tuple(fold_text(chunk_text[u.s : u.e], rules=_rules) for u in units),
        blocks=blocks,
        bfold={b: fold_text(chunk_text[b[0] : b[1]], rules=_rules).text for b in blocks},
        rules=_rules,
        section_src=section_path or "",
        lex=neglex.lexicon_languages(lexicon_label),
    )


def boundary_view(view: SupportView) -> SupportView | None:
    """W1-7 / OI-1132 (owner R-147-149; DESIGN-W17-SAFE-r1 2.2): ``view`` under its rules' SCRIPT-BOUNDARY twin
    (``rules.boundary_view()``, R-FA-SB), or None when its rules have none (every view not read under the production fa
    rules). The twin FOLDS exactly as its base rules do (only the reading inside :func:`validate` differs), so the view
    is the same text, folds, units and offsets with the twin's rules: derived here, never a second :func:`build_view`
    (the chunk's language label keeps its ONE way into the validator, CD-9)."""
    rules = view.rules.boundary_view()
    return None if rules is None else dataclasses.replace(view, rules=rules)


def lines(view: SupportView) -> list[tuple[int, int]]:
    """The judge's LINE INDEX: line i = locality unit i, as chunk-local ``(start, end)`` (whitespace
    trimmed)."""
    return [_strip(view.text, u.s, u.e) for u in view.units]


# ----------------------------------------------------------------------------- field evidence
#: W1-7 (R-FA-SB site 2): today's ``\w+`` regex, split at the rule's switches only while a boundary view is read.
_WORD = WordTokenizer()
_ELLIPSIS = re.compile(r"\.{3,}")
_BREAK = "\x00"
#: Bare truth tokens: a boolean whose value_raw is one of these asserts through its ATTRIBUTE surface; a
#: FALSE-class token flips the claim's polarity (``false`` + attribute = the attribute is negated; r2 MAJOR-1).
_TRUE_TOKENS = frozenset({"true", "yes", "да", "истина", "是", "sí", "si", "verdadero"})
_FALSE_TOKENS = frozenset({"false", "no", "нет", "ложь", "否", "falso"})
_BARE_TRUTH = _TRUE_TOKENS | _FALSE_TOKENS
NEG: frozenset[str] = frozenset(
    {
        "not",
        "no",
        "never",
        "none",
        "without",
        "cannot",
        "neither",
        "nor",
        "n't",
        "не",
        "нет",
        "ни",
        "без",
        "никогда",
        "ні",
        "sin",
        "nunca",
    }
)
NEG_HAN = frozenset("不没無无未非")
#: N3 (pre-reset item C8, controller decision D-1664, lane s147-neg): the single-character Han cues are read inside
#: ordinary words too. A NEG_HAN character inside an occurrence of one of these CLOSED, lexicalised words negates nothing
#: and is no cue (simplified and traditional spellings). Left out on purpose: the open class of 非- / 无- / 不- prefixed
#: adjectives (非线性, 非法, 不安全, 不合格: a lexical negation of the term, decided by no list here), words whose cue
#: does negate (没有, 无法, 不能, 不得, 不应, 不宜, 无需, 未经, 除非, 而非, 无关, 未知) and the BOUND phrases
#: (不小于, 不超过, 不应低于 ...: 'at least' / 'at most'), which are a separate decision (the lane's report). The list
#: was checked by the zero-model two-direction replay of the stored extractions (R-147-13); Fable 5.2 reviews it.
#: A change to this list or to NEG_HAN_NEGATING is a RULE move: bump VALIDATOR_VERSION's minor (no stamp sha covers the
#: lists; test_support_view's rule-source pin reds on any byte of this file and asks for exactly that; REVIEW-NEG m4).
NEG_HAN_ORDINARY: frozenset[str] = frozenset(
    {
        "非常",  # very
        "非凡",  # extraordinary
        "非洲",  # Africa
        "无非",  # nothing but
        "無非",
        "非但",  # not only
        "不同",  # different
        "不过",  # however / only
        "不過",
        "不断",  # continuously
        "不斷",
        "不仅",  # not only
        "不僅",
        "不但",
        "不只",
        "不管",  # no matter
        "不论",  # regardless
        "不論",
        "无论",
        "無論",
        "不得不",  # have to
        "不久",  # soon
        "差不多",  # almost
        "不错",  # pretty good
        "不錯",
        "不时",  # from time to time
        "不時",
        "不良",  # adverse / bad
        "不间断",  # uninterrupted
        "不間斷",
        "不变",  # unchanged / constant
        "不變",
        "不可变",  # immutable
        "不可變",
        "未来",  # future
        "未來",
        "无线",  # wireless
        "無線",
        "无菌",  # sterile
        "無菌",
        "无障碍",  # barrier-free
        "無障礙",
        "无害",  # harmless
        "無害",
        "无功",  # reactive (power)
        "無功",
        "无数",  # countless
        "無數",
        "无限",  # unlimited
        "無限",
        "无比",  # incomparably
        "無比",
        "无疑",  # undoubtedly
        "無疑",
        "无机",  # inorganic
        "無機",
        "无源",  # passive (circuit)
        "無源",
        "无缝",  # seamless
        "無縫",
        "无形",  # intangible
        "無形",
        "无偿",  # free of charge
        "無償",
        "无损",  # lossless / non-destructive
        "無損",
        "无人机",  # drone
        "無人機",
    }
)
#: A cue character inside an occurrence of one of these NEGATING words stays a cue even where an ordinary word also covers
#: it (« 并非常见 » 'is not common' holds 非常; « 从不间断 » 'never interrupted' holds 不间断; « 不同意 » 'disagree'
#: holds 不同; the bound « 不少于 » holds no ordinary word but stays listed so a later entry cannot mask it). Chinese is
#: unsegmented, so an ordinary word also matches inside a NEGATED extension; the extensions the replay's census found in
#: the store are listed here (« 无数据 » 'no data' holds 无数, « 不同步 » 'not synchronised' 不同, « 不断开 » 'not
#: disconnected' 不断, « 无损伤 » 'no injury' 无损, « 非常住 » / « 非常规 » 'non-resident' / 'unconventional' 非常: a 非-
#: adjective stays a cue like every other one). « 是非 » ('right and wrong') is NOT an ordinary word: it matches inside
#: « 是 » + a 非- adjective ('is non-resident').
NEG_HAN_NEGATING: frozenset[str] = frozenset(
    {
        "并非",
        "並非",
        "绝非",
        "絕非",
        "决非",
        "決非",
        "并不",
        "並不",
        "从不",
        "從不",
        "决不",
        "決不",
        "绝不",
        "絕不",
        "毫不",
        "并无",
        "並無",
        "毫无",
        "毫無",
        "绝无",
        "絕無",
        "并未",
        "並未",
        "从未",
        "從未",
        "尚未",
        "不同意",
        "不等于",
        "不等於",
        "不少于",
        "不少於",
        "不多于",
        "不多於",
        "无数据",
        "無數據",
        "不同步",
        "不断开",
        "不斷開",
        "无损伤",
        "無損傷",
        "非常住",
        "非常规",
        "非常規",
    }
)


def _han_word_re(words: frozenset[str]) -> re.Pattern[str]:
    """Every occurrence (overlapping ones too) of any of ``words``: a zero-width lookahead at each start, the longest
    word first."""
    alt = "|".join(re.escape(w) for w in sorted(words, key=lambda w: (-len(w), w)))
    return re.compile(f"(?=({alt}))")


_HAN_ORDINARY_RE = _han_word_re(NEG_HAN_ORDINARY)
_HAN_NEGATING_RE = _han_word_re(NEG_HAN_NEGATING)


def han_ordinary_mask(folded: str) -> frozenset[int]:
    """N3: the positions of the NEG_HAN characters of ``folded`` that sit inside an ordinary word
    (:data:`NEG_HAN_ORDINARY`) and inside no negating word (:data:`NEG_HAN_NEGATING`): they are no cue."""
    if not any(c in NEG_HAN for c in folded):
        return frozenset()
    masked = {
        i
        for m in _HAN_ORDINARY_RE.finditer(folded)
        for i in range(m.start(), m.start() + len(m.group(1)))
        if folded[i] in NEG_HAN
    }
    if not masked:
        return frozenset()
    kept = {
        i
        for m in _HAN_NEGATING_RE.finditer(folded)
        for i in range(m.start(), m.start() + len(m.group(1)))
    }
    return frozenset(masked - kept)


def neg_cue(folded: str, rules: FoldRules = DEFAULT_RULES) -> list[tuple[int, int]]:
    """Negation cue positions (folded ``(start, end)``), in text order: the default reader (:data:`NEG`,
    :data:`NEG_HAN` outside the ordinary words of :func:`han_ordinary_mask`, N3) plus the cues the view's rules add
    (ruling R-142-77: the Persian cues of an fa view; R-147-15: the five languages' tables; none for the default rules,
    so every other chunk reads exactly the default reader's cues)."""
    pos = [
        (m.start(), m.end())
        for m in re.finditer(r"\w+(?:'t)?", folded)
        if m.group(0) in NEG or m.group(0).endswith("n't")
    ]
    ordinary = han_ordinary_mask(folded)
    pos += [(i, i + 1) for i, c in enumerate(folded) if c in NEG_HAN and i not in ordinary]
    pos += rules.extra_neg_cues(folded)
    return sorted(pos)


# ---------------------------------------------- v2.12 (OI-1249): NUMBERING is no negation cue (validator and judge)
#: U+2116 NUMERO SIGN: the fold spells it "no"; it numbers, it never negates.
_NUMERO = "№"
#: (T2) a "no" followed by "." and a digit (markup before the digit allowed) or by "." and a table-cell pipe: "No. 5",
#: "No.5", "No. **5**", "| No. |" (the judge's card r4 MINOR-4 / r5 MINOR-2 rule, read by the validator too since v2.12)
_NUMBERING_DOT = re.compile(r"\.\s*[*_`~]*\d|\.\s*\|")
#: (T2) a "no." that ENDS the unit, numbering when the text right after the unit starts with a digit (the sentence
#: splitter cuts "No. 5" after "No.")
_LINE_END_DOT = re.compile(r"\.\s*")
_NEXT_DIGIT = re.compile(r"\s*[*_`~]*\d")
#: (T3) a written "No" followed by whitespace and a digit
_SPACE_DIGIT = re.compile(r"\s+[*_`~]*\d")
#: (T3) the SOURCE characters after which a written "No" opens a sentence, a cell, a list item, a heading or a quotation
#: (there "No 5" may be an answer or a negation: it stays a cue); a line break opens one too (:data:`_LINE_BREAKS`)
_SENTENCE_OPEN = frozenset(".!?:;|([{<\"'«“‘„‹-–—•·*#>…。！？：；")
_LINE_BREAKS = frozenset("\n\r\x0b\x0c\x1c\x1d\x1e\x85  ")
#: (T3, REVIEW-OI1249-code m-2) a list item's MARKER alone before a written "No" opens the item too: an enumerator
#: ("a)", "(b)", "1)", "[2]", "iv)", a Cyrillic letter + ")") or one to three symbols (a check mark, an arrow, a
#: guillemet); read from where the unit splitter starts a unit (:data:`_UNIT_START`), so the validator's merged region
#: and the judge's line read the same prefix
_LIST_MARKER = re.compile(
    r"\s*(?:[(\[]?(?:\d{1,3}|[^\W\d_]|[ivxlcdm]{1,6}|[IVXLCDM]{1,6})[)\]]|[^\w\s]{1,3})\s*"
)
_UNIT_START = re.compile(r"\n|(?<=[.!?;])\s+|(?<=[。！？；])")


def _sign_made(c: str) -> bool:
    """(T1) A source character the fold spells as a letter although it is a SIGN: U+2116 NUMERO SIGN ("no"), or a
    superscript letter (``<super>`` decomposition: the ordinal indicators U+00BA / U+00AA of "Nº 5" / "nº 5",
    numero in es / pt / it; REVIEW-OI1239-code m-a reads them as signs for the identifier glue too). A compatibility
    ideograph or a Kangxi radical a PDF writes for a Han character is NOT one: it is that character, written."""
    return c == _NUMERO or unicodedata.decomposition(c).startswith(_SIGN_LETTER)


def _opens_sentence(ft: FoldedText, s: int) -> bool:
    """(T3) Whether the folded cue at ``s`` stands where the SOURCE opens a sentence, a line, a cell or a list item: the
    unit starts there, a line break precedes it, or the last visible source character before it is one of
    :data:`_SENTENCE_OPEN` (read on the source: the fold turns every line break into a space), or only a list item's
    marker stands before it in its unit (:data:`_LIST_MARKER`, REVIEW-OI1249-code m-2: "a) No 5", "\u2713 No 5")."""
    head = ft.source[: ft.src_start[s]]
    body = head.rstrip()
    if not body or not _LINE_BREAKS.isdisjoint(head[len(body) :]) or body[-1] in _SENTENCE_OPEN:
        return True
    start = max((m.end() for m in _UNIT_START.finditer(head)), default=0)
    return _LIST_MARKER.fullmatch(head, start) is not None


def numbering_cue(ft: FoldedText, s: int, e: int, after: str = "") -> bool:
    """v2.12 (OI-1249): whether the negation cue at folded ``[s, e)`` of ``ft`` is NUMBERING, never a negation:

    (T1) a letter of the cue is a SIGN in the source (:func:`_sign_made`): "№ 5", "№ 5", "Nº 5",
         "№ п/п", whatever follows (the sign never negates);
    (T2) "no" (any case) followed by "." and a digit or a table-cell pipe, or a unit-final "no." whose next text
         (``after``, the chunk text right after the unit) starts with a digit: "No. 5", "no.5", "| No. |";
    (T3) "No" WRITTEN with a capital N and a small o, inside a sentence (:func:`_opens_sentence` False), followed by
         whitespace and a digit: "Regulation (EU) No 1025/2012", "Chanel No 5".

    Still cues: "no 12" / "no 2019 data" / "NO 5" (a small or all-capital "no" before a number: the judge card's dot
    rule), a "No 5" that opens a sentence, a line or a cell ("No 5 units were sold"), "no," / a final "No." with no
    digit after it. A folded string read as its own source (:func:`_as_source`) carries no sign and no letter case:
    only T2 reads there (the judge's l4_cues on a bare string, as before v2.12)."""
    t = ft.text
    if any(t[i].isalpha() and _sign_made(ft.source[ft.src_start[i]]) for i in range(s, e)):
        return True
    if t[s:e] != "no":
        return False
    if _NUMBERING_DOT.match(t, e) or (_LINE_END_DOT.fullmatch(t, e) and _NEXT_DIGIT.match(after)):
        return True
    n, o = ft.source[ft.src_start[s]], ft.source[ft.src_start[s + 1]]
    return (
        n.isupper()
        and o.islower()
        and _SPACE_DIGIT.match(t, e) is not None
        and not _opens_sentence(ft, s)
    )


# ------------------------------------- v2.13 (OI-1256, D-2428): a pt 'no' that is the contraction em + o is no cue
#: In Portuguese 'no' is the contraction em + o ('in the'), or the enclitic pronoun after a hyphen ('põe-no'); Portuguese
#: negates with 'não' (the pt table, R-147-15). The default reader's 'no' (``NEG``) misread the contraction as a negation
#: in every pt chunk. Under the pt rule set ONLY (``NEG_CUE_RULES['pt']``, R-147-15's per-language door; no global
#: ``NEG`` change) a 'no' is the contraction BY POSITION (:func:`pt_contraction`, rule R2 of the OI-1255 / OI-1256
#: investigation, REPORT-OI1255-1256-r0 section 4, with REVIEW-OI1255-1256-r0 section 5.2's corrected list): a hyphen
#: glues it to the word before, or a digit follows, or a WORD follows that is not on this closed list of the verb, clitic
#: and adverb forms after which a 'no' is a SENTENTIAL negation in es / en text quoted or mislabelled in a pt chunk
#: ('no es', 'no hay', 'no tiene', 'no longer'). It stays a cue where nothing or punctuation follows it on its unit (a
#: standalone answer: 'No', 'No.', 'no,', '| No |') and before a listed word. Pruned from the investigation's frozen list
#: (pt words after the contraction): 'poder' ('no poder público'), 'solo' ('no solo', the soil), 'ser' ('no ser humano')
#: and 'do' ('no do ano'); 'ha' stays ('no ha' is frequent es; a hectare does not follow em + o).
PT_NO_FOLLOW_KEEP: frozenset[str] = frozenset(
    {
        # es: ser / estar / haber / tener / poder / deber / existir / hacer ... (3rd person and the infinitive)
        "es",
        "está",
        "están",
        "son",
        "era",
        "eran",
        "fue",
        "fueron",
        "será",
        "serán",
        "sería",
        "estar",
        "estaba",
        "estaban",
        "ha",
        "han",
        "hay",
        "había",
        "haber",
        "habrá",
        "tiene",
        "tienen",
        "tenía",
        "tener",
        "puede",
        "pueden",
        "podía",
        "podrá",
        "debe",
        "deben",
        "debía",
        "deber",
        "existe",
        "existen",
        "existía",
        "hace",
        "hacen",
        "incluye",
        "incluyen",
        "requiere",
        "requieren",
        "aplica",
        "aplican",
        "permite",
        "permiten",
        "contiene",
        "cumple",
        "presenta",
        "obstante",
        "sólo",
        "siempre",
        "todos",
        "todas",
        "hubo",
        # es clitics before the verb
        "se",
        "lo",
        "le",
        "les",
        "me",
        "te",
        "os",
        # en
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "can",
        "could",
        "will",
        "would",
        "shall",
        "should",
        "may",
        "might",
        "must",
        "does",
        "did",
        "has",
        "have",
        "had",
        "longer",
        "more",
        "one",
        "other",
        "such",
        "need",
        "matter",
        "way",
        "not",
        "data",
        "information",
        "access",
        "support",
        "changes",
        "change",
        "further",
        "action",
        "known",
    }
)
#: REVIEW-OI1255-1256-r0 section 5.2: split by the SOURCE case, never pruned. Written in capitals after a 'no' that is not
#: itself all capitals, « ES » / « SE » is a state or region abbreviation ('no ES' = in Espírito Santo): the contraction.
#: Written with a small letter it is the Spanish verb / clitic ('no es', 'no se'): a cue. In an all-capitals 'NO ES' the
#: case tells nothing and the list decides (a cue, as before v2.13).
PT_NO_CASE_SPLIT: frozenset[str] = frozenset({"es", "se"})
#: opening characters skipped before the next word (quotes, brackets, markup)
_PT_OPENERS = "\"'«“‘„‹([{*_`~"
_PT_WORD = re.compile(r"\w+")


def _pt_next(t: str, e: int) -> tuple[str, int, int]:
    """``(kind, start, end)`` of what follows the cue ending at ``e`` on the folded unit ``t``: kind ``word`` (a word,
    after spaces and openers), ``digit`` (a word starting with a digit), ``punct`` (anything else) or ``end``."""
    i = e
    while i < len(t) and t[i].isspace():
        i += 1
    while i < len(t) and t[i] in _PT_OPENERS:
        i += 1
    if i >= len(t):
        return "end", i, i
    m = _PT_WORD.match(t, i)
    if m is None:
        return "punct", i, i + 1
    return ("digit" if m.group(0)[0].isdigit() else "word"), m.start(), m.end()


def pt_contraction(ft: FoldedText, s: int, e: int, rules: FoldRules) -> bool:
    """v2.13 (OI-1256): whether the cue at folded ``[s, e)`` of ``ft`` is the Portuguese contraction em + o (or the
    enclitic pronoun), never a negation: only a 'no' under the pt rule set (:data:`NEG_CUE_RULES` ``pt``), by position
    (:data:`PT_NO_FOLLOW_KEEP`, :data:`PT_NO_CASE_SPLIT`). False for every other cue and every other rule set."""
    if not (isinstance(rules, NegCueRules) and rules.neg_lang == "pt") or ft.text[s:e] != "no":
        return False
    t = ft.text
    if s > 1 and t[s - 1] == "-" and t[s - 2].isalpha():  # 'põe-no': the enclitic pronoun
        return True
    kind, ws, we = _pt_next(t, e)
    if kind == "digit":  # 'no 5º andar'
        return True
    if kind != "word":  # a standalone answer: 'No', 'No.', 'no,', '| No |'
        return False
    w = t[ws:we]
    if w in PT_NO_CASE_SPLIT:
        no_src = ft.source[ft.src_start[s] : ft.src_end[e - 1]]
        w_src = ft.source[ft.src_start[ws] : ft.src_end[we - 1]]
        return w_src.isupper() and not no_src.isupper()
    return w not in PT_NO_FOLLOW_KEEP


def read_cues(
    unit: str | FoldedText, rules: FoldRules = DEFAULT_RULES, after: str = ""
) -> list[tuple[int, int]]:
    """v2.12 (OI-1249): the negation cues of a folded unit as the validator AND the judge's post-check read them: every
    cue of :func:`neg_cue` that is not numbering (:func:`numbering_cue`), nor (v2.13, OI-1256, the pt rule set only) a pt
    'no' that is the contraction em + o (:func:`pt_contraction`). ``after`` = the chunk text right after the unit (T2's
    unit-final "no."). A folded string alone is read as its own source (:func:`_as_source`: no letter case).

    ONE READER, NOT ONE INPUT (REVIEW-OI1249-code m-5): the validator reads a REGION (one unit, or several units merged)
    and the judge's post-check reads one unit's LINE, so at a unit boundary the judge's line can read a cue that the
    validator's merged region does not, never the reverse (judge-stricter only; 0 corpus records at the review). Two
    shapes: T3 across a line break (a "No" ending a line before a digit-led next line: the region's fold joins them, the
    line alone has no line-end form for T3; m-2 (b) declined), and T2's pipe form across a unit boundary (a unit-final
    "no." whose next unit opens with "|": the region reads "no. |", the line's ``after`` needs a digit)."""
    ft = unit if isinstance(unit, FoldedText) else _as_source(unit)
    return [
        c
        for c in neg_cue(ft.text, rules)
        if not numbering_cue(ft, c[0], c[1], after) and not pt_contraction(ft, c[0], c[1], rules)
    ]


# ------------------------------------------------- R-147-15: the narrower affirming refusal (five languages only)
def clause_ids(folded: str) -> list[int]:
    """A clause index per character of a folded unit: a new clause starts AFTER each clause punctuation character
    (``support_folds.CLAUSE_PUNCT``), except a ',' or ':' between two digits; a '-' splits only when a space stands on
    both sides of it. The punctuation character itself belongs to the clause it ends."""
    out: list[int] = []
    cid = 0
    n = len(folded)
    for i, c in enumerate(folded):
        out.append(cid)
        prev = folded[i - 1] if i > 0 else ""
        nxt = folded[i + 1] if i + 1 < n else ""
        if c in CLAUSE_PUNCT:
            if c in ",:" and prev.isdigit() and nxt.isdigit():
                continue
            cid += 1
        elif c == "-" and prev == " " and nxt == " ":
            cid += 1
    return out


def _word_spans(hay: str, word: str) -> list[tuple[int, int]]:
    return [
        (m.start(), m.end()) for m in re.finditer(r"(?<!\w)" + re.escape(word) + r"(?!\w)", hay)
    ]


def governing_cues(
    unit: str | FoldedText,
    cues: list[tuple[int, int]],
    f: _Fields,
    rules: FoldRules,
    value_spans: list[tuple[int, int]] | None = None,
) -> list[tuple[int, int]]:
    """Owner ruling R-147-15 (option (c)): the cues of a folded unit that count against an AFFIRMING claim. Under every
    rule set but the five languages' (:meth:`FoldRules.governing_refusal` False) that is EVERY cue, exactly as before.

    Under the five languages' rule sets a cue counts only where it GOVERNS the fact: it is not part of the claim's own
    value (inside a value anchor, or a word of the folded value: « non disponible » states its own polarity, as a
    boolean phrase carrying its cue already does), and it lies in a clause (:func:`clause_ids`) that holds one of the
    claim's ANCHORS on the unit: the value (``value_spans`` when the caller placed it, else the value's numerals or its
    text found on the unit), the entity, or a content word (at least ``GOVERN_MIN_LETTERS`` letters) of the attribute or
    the value. With no anchor on the unit every cue that is not part of the value counts (the old rule).

    ``unit`` is the unit's FoldedText (v2.11, OI-1239: the value's numerals are read with their source edges,
    :func:`_text_numerals`); a folded string alone is read as its own source (:func:`_as_source`)."""
    if not rules.governing_refusal() or not cues:
        return list(cues)
    uft = unit if isinstance(unit, FoldedText) else _as_source(unit)
    unit_f = uft.text
    vals = [sp for sp in (value_spans or []) if sp[0] < sp[1]]
    if not vals:
        if f.vnums:
            hay = _text_numerals(uft, rules)
            vals = [(n.s, n.e) for n in hay if any(n.matches(v) for v in f.vnums)]
        else:
            ok, _, anc = _hit(f, uft, rules)
            if ok and anc is not None:
                vals = [anc]
    vfold = f.phrase or f.vtext or fold(f.vraw, rules=rules)
    own_words = set(_WORD.findall(vfold))
    anchors = list(vals)
    epos = _ent_pos(unit_f, f.ent, rules.entity_word_boundary)
    if epos is not None:
        anchors.append(epos)
    for w in set(_WORD.findall(fold(f.attr, rules=rules))) | own_words:
        if len(w) >= GOVERN_MIN_LETTERS and not w.isdigit() and not neg_cue(w, rules):
            anchors += _word_spans(unit_f, w)

    def own(c: tuple[int, int]) -> bool:
        return any(s <= c[0] < e for s, e in vals) or (
            bool(_WORD.findall(unit_f[c[0] : c[1]]))
            and all(w in own_words for w in _WORD.findall(unit_f[c[0] : c[1]]))
        )

    if not anchors:
        return [c for c in cues if not own(c)]
    cid = clause_ids(unit_f)
    held = {cid[i] for s, e in anchors for i in range(s, min(max(e, s + 1), len(cid)))}
    return [c for c in cues if not own(c) and c[0] < len(cid) and cid[c[0]] in held]


# --------------------------------------- v2.13 (OI-1255, D-2428): the NEGATION LEXICON, satisfy-only (negating facts)
def _word_of(word: str, hay: str) -> bool:
    """``word`` (a folded lexicon hit) is one whole ``\\w+`` token of the folded ``hay``; a Han hit: a substring of it. A
    hit of two tokens (an L bigram) is no token of anything."""
    if any(_is_han(c) for c in word):
        return word in hay
    return word in set(_WORD.findall(hay))


def _names_entity(word: str, f: _Fields, rules: FoldRules) -> bool:
    """REVIEW-OI1255-1256-r0 section 3 (es « ni », the G tier's note): the hit is a word of the fact's ENTITY and of
    neither its attribute nor (the caller's test) its value: « Ni » (nickel) in « Ni-MH » names the entity, it negates
    nothing. Such a G hit is not admitted."""
    return bool(f.ent) and _word_of(word, f.ent) and not _word_of(word, fold(f.attr, rules=rules))


#: v2.14 (OI-1341): the ``polarity_by`` entry of :func:`_pt_capital_no`.
PT_CAPITAL_NO = "pt:NO"
_NO_TOKEN = re.compile(r"(?<!\w)no(?!\w)")


def _pt_capital_no(
    ft: FoldedText, rules: FoldRules, vals: list[tuple[int, int]]
) -> neglex.LexHit | None:
    """v2.14 (OI-1341, D-3692), the pt rule set only: the "NO" that opens the fact's OWN VALUE on the unit is a negation
    where it is written in capitals, the value's next word is too, and the unit has a small letter elsewhere (so the
    capitals mean something): "| porta | aberta | NO LINK |". :func:`pt_contraction` reads that "no" as em + o by
    position; here the value itself is a status word pasted from English / Spanish. Narrow on purpose: any "no" in the
    value would let "no Brasil" satisfy a wrongly negating fact (the plant of the OI-1341 review: 0 of 884 admitted by
    this form, all but 73 by the wide one). ``ft`` read as its own source (:func:`_as_source`) has no letter case: None."""
    if not (isinstance(rules, NegCueRules) and rules.neg_lang == "pt"):
        return None
    if not any(c.islower() for c in ft.source):
        return None

    def capitals(a: int, b: int) -> bool:
        return ft.source[ft.src_start[a] : ft.src_end[b - 1]].isupper()

    for a, b in vals:
        if _NO_TOKEN.match(ft.text, a) is None or not capitals(a, a + 2):
            continue
        kind, ws, we = _pt_next(ft.text, a + 2)
        if kind == "word" and we <= b and capitals(ws, we):
            return neglex.LexHit(a, a + 2, "G", PT_CAPITAL_NO)
    return None


def lexical_negation(
    unit: str | FoldedText,
    langs: tuple[str, ...],
    f: _Fields,
    rules: FoldRules,
    value_spans: list[tuple[int, int]] | None = None,
) -> neglex.LexHit | None:
    """v2.13 (OI-1255; controller D-2428; REVIEW-OI1255-1256-r0 section 4.3): the first ADMITTED negation-lexicon hit of a
    folded unit (``support_lexicon.hits``, the lexicon languages ``langs`` of the chunk's own label), or None.

    Read ONLY where a fact the validator reads as NEGATING (after the FALSE-token flip) finds no cue on the unit it is
    read on (:func:`read_cues`): :func:`_read`, and the judge's post-check on its line (``support_judge.postcheck``), one
    reader on both sides. Never on the chunk-wide boolean read (:func:`_no_value`), never for an affirming fact: the
    lexicon can only SATISFY a negating fact's polarity, never refuse or lower anything.

    Admitted: a G (grammatical) hit, unless it is only a word of the fact's entity (:func:`_names_entity`); an L
    (lexical) hit only as the fact's OWN VALUE (the review's arm GX). A hit that starts inside a value anchor on the unit,
    or is a whole token of the folded value (a Han hit: a substring of it; an fa bigram by position only), is the fact's
    own wording. The L tables ship EMPTY in support-v2.13 (D-2428): they go on as their own rule minor.
    One reader, but NOT "the judge's line reads what the region does, never the reverse" (REVIEW-V213-code m-7): unlike a
    cue, a lexicon word hyphen-wrapped across a line break is joined by the region's fold and read here on the region, but
    not on the judge's single line, so for a negating fact the judge can be stricter than the validator, never looser.
    ``value_spans``: the value anchors the caller placed on the unit (:func:`_read`: its own); None = found here (the
    value's numerals, else the text matcher's anchor).
    v2.14 (OI-1341): under the pt rule set a capital "NO" that opens the fact's own value is a hit too
    (:func:`_pt_capital_no`; the rules choose it, not ``langs``)."""
    uft = unit if isinstance(unit, FoldedText) else _as_source(unit)
    found = neglex.hits(uft.text, langs)
    if not found and not (isinstance(rules, NegCueRules) and rules.neg_lang == "pt"):
        return None
    if value_spans is None:
        if f.vnums:
            vals = [
                (n.s, n.e) for n in _text_numerals(uft, rules) if any(n.matches(v) for v in f.vnums)
            ]
        else:
            ok, _, anc = _hit(f, uft, rules)
            vals = [anc] if ok and anc is not None else []
    else:
        vals = list(value_spans)
    vfold = f.phrase or f.vtext or fold(f.vraw, rules=rules)
    for h in found:
        word = uft.text[h.s : h.e]
        own_value = any(a <= h.s < b for a, b in vals) or _word_of(word, vfold)
        if h.tier == "L" and not own_value:
            continue
        if not own_value and _names_entity(word, f, rules):
            continue
        return h
    return _pt_capital_no(uft, rules, vals)


def _alnum(s: str) -> str:
    return " ".join(_WORD.findall(s))


def _tokens(s: str) -> list[str]:
    return [t for t in _WORD.findall(s) if len(t) >= 2 or t.isdigit()]


def _edge_ok(hay: str, i: int, j: int) -> bool:
    """A word boundary between ``hay[i]`` and ``hay[j]`` (adjacent): either side is not a word character,
    or the script changes between Han and non-Han (``Nacos注册中心`` has a boundary after ``nacos``)."""
    if i < 0 or j >= len(hay):
        return True
    a, b = hay[i], hay[j]
    if not _WORD.match(a) or not _WORD.match(b) or _is_han(a) != _is_han(b):
        return True
    # W1-7 (R-FA-SB site 1): under the safe form's second reading only, an Arabic letter / digit-or-Latin switch too
    return script_boundary_on() and script_switch(a, b)


#: CLOSED inflection suffix tables (r2 MINOR-1), by the script of the entity's LAST letter, longest first.
#: en / es: the plural -s / -es (a possessive 's is already a word boundary). ru: the noun case / number endings
#: (а у ы и е — gen / dat / nom-pl / prep; ом ой ей ам ах ов ев ью ям ях; ами ями). No table for any other script.
_SUFFIXES_LATIN: tuple[str, ...] = ("es", "s")
_SUFFIXES_CYRILLIC: tuple[str, ...] = (
    "ами", "ями", "ом", "ой", "ей", "ам", "ах", "ов", "ев", "ью", "ям", "ях", "а", "у", "ы", "и", "е", "ю", "я",
)  # fmt: skip


#: ru REPLACED endings (r3 MINOR-2): a Cyrillic entity of >= 4 letters ending in а / я / ь / й also matches its stem
#: (the entity minus that letter) + one of these endings (нефть -> нефти, сеть -> сетями, вода -> воды). A stem change
#: (день -> дни, a fleeting vowel) is NOT reached — ledgered for L3.
_REPLACED_FINALS = "аяьй"
_REPLACED_CYRILLIC: tuple[str, ...] = (
    "ами", "ями", "ой", "ей", "ою", "ею", "ью", "ам", "ям", "ах", "ях", "ы", "и", "е", "у", "ю", "я", "а",
)  # fmt: skip

#: v2.5 (OI-1081) — the TOKEN tables. A short (< 6 letters) all-Cyrillic entity token of a multi-token entity (or a
#: one-token entity the whole-entity test missed) matches a hay WORD equal to the token itself or to one of these
#: closed forms, on both word boundaries (never a longer word: ``сред`` never matches ``средировано``):
#:   noun     token (>= 3 letters) + :data:`_SUFFIXES_CYRILLIC`                  (``банк`` -> ``банка``, ``газ`` -> ``газу``)
#:   replaced token (>= 4) ending in а / я / ь / й: stem + :data:`_REPLACED_CYRILLIC` (``сеть`` -> ``сети``)
#:   plural   token (>= 4) ending in о / е / ы / и: stem + :data:`_PLURAL_CYRILLIC`   (``право`` -> ``права``,
#:            ``цены`` -> ``ценах``, ``поле`` -> ``поля``); -ов / -ев only on a ы / и final (:data:`_PLURAL_YI_CYRILLIC`)
#:   adj      token (>= 5) ending in an adjective ending of :data:`_ADJ_FINALS`: stem + :data:`_ADJ_ENDINGS`
#:            (``новая`` -> ``новой``, ``малый`` -> ``малого``)
#: NOT reached (ledgered, OI-1081): the zero ending (``книга`` -> ``книг``), the fleeting vowel (``рынок`` -> ``рынка``),
#: any stem change, a token of >= 6 letters (its 5-char prefix rule is unchanged), any non-Cyrillic token, an inflected
#: form written with a stress mark or a zero-width character on it (fails closed, v2.6). v2.9 (OI-1101) reads the zero
#: ending, the fleeting vowel in its suffix classes, a long token's closed forms and a stressed form (the families below);
#: a zero-width character still fails closed.
_TOKEN_SHORT = 6
_PLURAL_FINALS = "оеыи"
#: v2.6 (D-790 m2): -ов / -ев replace only a ы / и final (банки -> банков); a neuter о / е final's genitive plural is the
#: zero ending (v2.9: zero_ao), and -ов on it reads another lexeme (метро -> метров). The v2.5 limit of an indeclinable
#: loanword colliding through the other endings (такси -> такса, пари -> пара) is closed by v2.9's :data:`_INDECLINABLE`.
_PLURAL_CYRILLIC: tuple[str, ...] = _REPLACED_CYRILLIC + ("ом", "ем")
_PLURAL_YI_CYRILLIC: tuple[str, ...] = _PLURAL_CYRILLIC + ("ов", "ев")
_ADJ_FINALS: tuple[str, ...] = ("ый", "ий", "ой", "ая", "яя", "ое", "ее", "ые", "ие")
_ADJ_ENDINGS: tuple[str, ...] = (
    "ыми", "ими", "ого", "его", "ому", "ему", "ым", "им", "ом", "ем", "ой", "ей", "ую", "юю", "ая", "яя", "ое",
    "ее", "ые", "ие", "ых", "их", "ою", "ею",
)  # fmt: skip
_CYRILLIC_WORD = re.compile(r"[Ѐ-ӿ]+")


#: v2.9 (OI-1101, lane s147-rufix; owner R-147-94) — the RARER forms, read from the residual entity drops of the
#: stored Russian facts (lane s147-rufix's replay report, REPORT-RUFIX-r1): each a CLOSED rule on the token's last
#: letters, producing whole words only (never a derivation):
#:   zero      the zero ending: a consonant + а -> the stem (zero_ao, ``книга`` -> ``книг``); ия / ие -> ий (zero_ia,
#:             ``линия`` -> ``линий``); a consonant + ы / и -> the stem (zero_yi, ``нормы`` -> ``норм``). A zero form is
#:             read only at :data:`_ZERO_MIN` letters or more (controller D-1961: a 3-letter one is too often another
#:             word: ``тема`` -> ``тем``, ``часы`` -> ``час``, ``мины`` -> ``мин``). Cut by the replay (D-1961): a
#:             neuter -о (``место`` -> ``мест``: no recovery, wrong-twin acceptances) and C + я -> ь (no recovery).
#:   fleeting  the fleeting vowel, ONLY in the suffix classes that have it (a stable vowel elsewhere reads another
#:             lexeme: ``город`` -> ``горда``, ``пакет`` -> ``пакта``, ``весь`` -> ``вся``): -ок / -ек / -ёк (fleet_ok,
#:             ``рынок`` -> ``рынка``), -ец (fleet_ec, ``конец`` -> ``конца``), -ел / -ёл (fleet_el, ``узел`` -> ``узла``)
#:             + :data:`_FLEETING_HARD`; -ень (fleet_soft, ``день`` -> ``дня``) + :data:`_FLEETING_SOFT`; and its
#:             insertion in the genitive plural: -Cка / -Cко -> -Cок, -ек after ж ч ш щ, й / ь -> е (ins_ka,
#:             ``сделка`` -> ``сделок``, ``пушка`` -> ``пушек``); -Cна / -Cло / -Cра ... -> -CоC / -CеC (ins_nlr,
#:             ``сосна`` -> ``сосен``, ``число`` -> ``чисел``)
#:   mya       the -мя nouns: -мя -> -мени, -менем, -мена, -мён, -менам, -менами, -менах (``время`` -> ``времени``)
#:   soft_em   a consonant + ь -> + ем / ём (the soft masculine instrumental: ``рубль`` -> ``рублем``)
_FLEETING_HARD: tuple[str, ...] = ("ами", "ом", "ов", "ам", "ах", "а", "у", "е", "ы", "и")
_FLEETING_SOFT: tuple[str, ...] = ("ями", "ем", "ём", "ей", "ям", "ях", "я", "ю", "е", "и")
_MYA_ENDINGS: tuple[str, ...] = ("енами", "енам", "енах", "енем", "ени", "ена", "ён")
_CYR_CONSONANTS = "бвгджзйклмнпрстфхцчшщ"
#: v2.9 (D-1961): the shortest zero-ending form read (letters).
_ZERO_MIN = 4
#: v2.9 — INDECLINABLE loanwords (OI-1101 limit (1)): a token in this CLOSED list never takes a table form, old or
#: new (``такси`` never reads ``такса``, ``пари`` never ``пара``); it matches as an exact word only. Lower case (the
#: fold casefolds). A change to this list is a RULE move: bump VALIDATOR_VERSION's minor.
_INDECLINABLE: frozenset[str] = frozenset(
    """
    метро кино пальто радио бюро депо кредо вето евро казино какао трио сальдо нетто брутто лото манго авокадо видео
    фото аудио танго табло ранчо эскимо кашпо ситро домино кимоно бистро болеро банджо рококо сомбреро
    кафе кофе шоссе пюре кашне купе резюме турне фойе ателье досье суфле филе безе желе клише кабаре драже портмоне
    реноме атташе пенсне декольте коммюнике кюре протеже
    такси пари жюри хобби леди алиби регби киви мини макси пенальти сафари салями спагетти конфетти граффити ассорти
    жалюзи шасси кепи колибри пони денди бигуди хаки иваси
    рагу кенгуру табу гуру какаду ревю меню интервью барбекю дежавю парвеню
    """.split()
)


@functools.lru_cache(maxsize=8192)
def _cyr_token_families(tok: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """The closed inflected forms of one all-Cyrillic token, BY FAMILY (``(family, forms)`` in a fixed order; the token
    itself is never among them); ``()`` for a non-Cyrillic token, a token shorter than 3 letters or an indeclinable
    loanword (:data:`_INDECLINABLE`). v2.5 / v2.6 (OI-1081): noun, replaced, plural, adj; v2.9 (OI-1101): zero,
    fleeting, mya, soft_em (tables above). The floors are by token length; a token of any length gets its families
    (a long token reads them beside its 5-char prefix rule: :func:`_ent_in`)."""
    if len(tok) < 3 or not _CYRILLIC_WORD.fullmatch(tok) or tok in _INDECLINABLE:
        return ()
    c = _CYR_CONSONANTS
    fam: list[tuple[str, list[str]]] = [("noun", [tok + s for s in _SUFFIXES_CYRILLIC])]
    if len(tok) >= 4 and tok[-1] in _REPLACED_FINALS:
        fam.append(("replaced", [tok[:-1] + e for e in _REPLACED_CYRILLIC]))
    if len(tok) >= 4 and tok[-1] in _PLURAL_FINALS:
        table = _PLURAL_YI_CYRILLIC if tok[-1] in "ыи" else _PLURAL_CYRILLIC
        fam.append(("plural", [tok[:-1] + e for e in table]))
    if len(tok) >= 5 and tok[-2:] in _ADJ_FINALS:
        fam.append(("adj", [tok[:-2] + e for e in _ADJ_ENDINGS]))
    if len(tok) - 1 >= _ZERO_MIN and tok[-1] == "а" and tok[-2] in c:
        fam.append(("zero_ao", [tok[:-1]]))
    if len(tok) >= _ZERO_MIN and tok[-2:] in ("ия", "ие"):
        fam.append(("zero_ia", [tok[:-1] + "й"]))
    if len(tok) - 1 >= _ZERO_MIN and tok[-1] in "ыи" and tok[-2] in c:
        fam.append(("zero_yi", [tok[:-1]]))
    if len(tok) >= 4 and tok[-1] in "кцл" and tok[-2] in "оеё" and tok[-3] in c:
        if tok[-1] == "к":
            cls = "fleet_ok"
        elif tok[-1] == "ц":
            cls = "fleet_ec" if tok[-2] == "е" else ""
        else:
            cls = "fleet_el" if tok[-2] in "её" else ""
        if cls:
            fam.append((cls, [tok[:-2] + tok[-1] + e for e in _FLEETING_HARD]))
    if len(tok) >= 4 and tok[-3:] in ("ень", "ёнь") and tok[-4] in c:
        fam.append(("fleet_soft", [tok[:-3] + "н" + e for e in _FLEETING_SOFT]))
    if len(tok) >= 4 and tok[-1] in "ао" and tok[-2] == "к" and tok[-3] in c + "ь":
        if tok[-3] in "жчшщ":
            fam.append(("ins_ka", [tok[:-2] + "ек"]))
        elif tok[-3] in "йь":
            fam.append(("ins_ka", [tok[:-3] + "ек"]))
        else:
            fam.append(("ins_ka", [tok[:-2] + "ок"]))
    elif len(tok) >= 4 and tok[-1] in "ао" and tok[-2] in "нлр" and tok[-3] in c:
        fam.append(("ins_nlr", [tok[:-2] + "о" + tok[-2], tok[:-2] + "е" + tok[-2]]))
    if tok.endswith("мя"):
        fam.append(("mya", [tok[:-1] + e for e in _MYA_ENDINGS]))
    if len(tok) >= 4 and tok[-1] == "ь" and tok[-2] in c:
        fam.append(("soft_em", [tok[:-1] + "ем", tok[:-1] + "ём"]))
    out: list[tuple[str, tuple[str, ...]]] = []
    seen = {tok}
    for name, forms in fam:
        new = tuple(f for f in dict.fromkeys(forms) if f not in seen)
        seen.update(new)
        if new:
            out.append((name, new))
    return tuple(out)


@functools.lru_cache(maxsize=8192)
def _cyr_token_forms(tok: str) -> tuple[str, ...]:
    """The closed inflected forms of one SHORT all-Cyrillic token (the token itself first), deduplicated, longest
    first after the token; ``(tok,)`` for any other token, a long one included (v2.5, OI-1081; the families,
    v2.9 OI-1101: :func:`_cyr_token_families`; a long token's forms: :func:`_long_token_pattern`)."""
    if len(tok) >= _TOKEN_SHORT:
        return (tok,)
    forms = {f for _name, fs in _cyr_token_families(tok) for f in fs}
    rest = sorted(forms, key=lambda f: (-len(f), f))
    return (tok, *rest)


#: v2.6 (D-790 m1): the characters an INFLECTED form's boundaries treat as part of the word — the stress marks U+0300 /
#: U+0301 and the zero-width format characters U+200B-U+200D, U+2060, U+FEFF, which the fold keeps and which are not
#: ``\w`` (so "банк" never reads the start of "банки\u0301ры"). The fold is NOT changed (FOLDS_SHA8 stays).
_IN_WORD = "\\w\u0300\u0301\u200b-\u200d\u2060\ufeff"


@functools.lru_cache(maxsize=8192)
def _token_pattern(tok: str) -> re.Pattern[str]:
    """The token itself on v2.4's ``\\w`` boundaries (unchanged), or one of its inflected forms on the stricter
    :data:`_IN_WORD` boundaries."""
    exact = r"(?<!\w)" + re.escape(tok) + r"(?!\w)"
    forms = _cyr_token_forms(tok)[1:]
    if not forms:
        return re.compile(exact)
    alts = "|".join(re.escape(f) for f in forms)
    return re.compile(exact + r"|(?<![" + _IN_WORD + r"])(?:" + alts + r")(?![" + _IN_WORD + r"])")


def _short_token_in(hay: str, tok: str) -> bool:
    """A SHORT entity token (< 6 characters) is in ``hay`` as a whole word, or (v2.5, OI-1081) as one of its closed
    Cyrillic inflected forms (:func:`_cyr_token_forms`). W1-7 (R-FA-SB site 3): under the safe form's second reading
    only, also a whole word of the rule's tokenizer (its lookarounds below are ``\\w``-based); outside that reading the
    first test is False and today's line decides alone."""
    if (
        script_boundary_on()
        and not _CYRILLIC_WORD.fullmatch(tok)
        and tok in set(_WORD.findall(hay))
    ):
        return True
    return _token_pattern(tok).search(hay) is not None


@functools.lru_cache(maxsize=8192)
def _long_token_pattern(tok: str) -> re.Pattern[str] | None:
    """v2.9 (OI-1101): one of a LONG (>= 6 letters) all-Cyrillic token's closed forms (:func:`_cyr_token_families`)
    as a whole word on the :data:`_IN_WORD` boundaries; ``None`` when it has none. It is read only where the token's
    5-char prefix rule fails: a form that changes the 5th letter (``личная`` -> ``личной``, ``уровень`` -> ``уровня``,
    ``оценка`` -> ``оценок``)."""
    forms = sorted(
        {f for _n, fs in _cyr_token_families(tok) for f in fs}, key=lambda f: (-len(f), f)
    )
    if not forms:
        return None
    alts = "|".join(re.escape(f) for f in forms)
    return re.compile(r"(?<![" + _IN_WORD + r"])(?:" + alts + r")(?![" + _IN_WORD + r"])")


def _long_token_in(hay: str, tok: str) -> bool:
    """A LONG entity token is in ``hay`` by its 5-char prefix at a word start (unchanged since v2.2) or, v2.9, as one
    of its closed Cyrillic forms (:func:`_long_token_pattern`)."""
    if _bounded_find(hay, tok[:5], right=False) >= 0:
        return True
    pat = _long_token_pattern(tok)
    return pat is not None and pat.search(hay) is not None


#: v2.9 (OI-1101 limit (2); owner R-147-94): the STRESS fold of the entity presence test. A stress mark (U+0300 grave,
#: U+0301 acute; NFKC has already mapped U+0340 / U+0341 to them) directly after a Cyrillic letter is deleted (a run of
#: marks at once), and the two precomposed stressed Cyrillic letters \u0450 (U+0450) / \u045d (U+045D) read as е / и — on
#: BOTH sides (the chunk's text and the entity), in :func:`_ent_in` only. ``сто\u0301имость`` is then ``стоимость`` and
#: ``банка\u0301`` is ``банка``; a stressed word is still ONE word, so a token never reads the start of a longer stressed word
#: (``банк`` never reads ``банки\u0301ры``: D-790 m1 holds). Offsets never come from the stress-folded copy: the entity anchor
#: (:func:`_ent_pos`) and every span read the chunk as folded (INV.01). A zero-width character stays part of the word
#: (v2.6, D-790 m1: no stored Russian fact was found dropped by one).
_STRESS_AFTER_CYRILLIC = re.compile("(?<=[\u0400-\u04ff])[\u0300\u0301]+")
_STRESSED_LETTERS = str.maketrans({"\u0450": "е", "\u045d": "и"})


def _unstress(s: str) -> str:
    """``s`` with its Cyrillic stress marks folded away (:data:`_STRESS_AFTER_CYRILLIC`); ``s`` itself when it has
    none (the common case: no copy)."""
    if "\u0301" not in s and "\u0300" not in s and "\u0450" not in s and "\u045d" not in s:
        return s
    return _STRESS_AFTER_CYRILLIC.sub("", s.translate(_STRESSED_LETTERS))


def _suffixes(ch: str) -> tuple[str, ...]:
    # Latin letters outside a-z and these accents (ç, ø, ß, ã, ê ...) get NO table: fail-closed on the entity
    # field — a strict right boundary still matches (r3 NIT-4)
    if "a" <= ch <= "z" or ch in "áéíóúñü":
        return _SUFFIXES_LATIN
    if "\u0400" <= ch <= "\u04ff":
        return _SUFFIXES_CYRILLIC
    return ()


def _right_ok(hay: str, needle: str, e: int) -> bool:
    """A right word boundary, or a CLOSED-table inflection suffix then a boundary, after an alphabetic needle
    of >= 3 characters (``host`` in ``hosts``, ``газ`` in ``газа``; never ``cat`` in ``catch``, ``газ`` in
    ``газета``, ``V1`` in ``V12``)."""
    if _edge_ok(hay, e - 1, e):
        return True
    if len(needle) < 3 or not needle[-1].isalpha():
        return False
    for suf in _suffixes(needle[-1]):
        if hay.startswith(suf, e) and _edge_ok(hay, e + len(suf) - 1, e + len(suf)):
            return True
    return False


def _bounded_find(hay: str, needle: str, right: bool = True) -> int:
    """First occurrence of ``needle`` in ``hay`` on a LEFT word boundary and (if asked) a right boundary or a
    closed-table inflection suffix; for a Cyrillic needle of >= 4 letters ending in а / я / ь / й (and ``right``)
    also its stem + a closed REPLACED ending then a boundary; -1 if none."""
    at = hay.find(needle)
    while at >= 0:
        e = at + len(needle)
        if _edge_ok(hay, at - 1, at) and (not right or _right_ok(hay, needle, e)):
            return at
        at = hay.find(needle, at + 1)
    if right and len(needle) >= 4 and needle[-1] in _REPLACED_FINALS:
        stem = needle[:-1]
        at = hay.find(stem)
        while at >= 0:
            e = at + len(stem)
            if _edge_ok(hay, at - 1, at) and any(
                hay.startswith(end, e) and _edge_ok(hay, e + len(end) - 1, e + len(end))
                for end in _REPLACED_CYRILLIC
            ):
                return at
            at = hay.find(stem, at + 1)
    return -1


def _ent_in(hay: str, ent: str, wb: bool = True) -> str | None:
    """Entity presence: ``exact`` (whole-token containment; plain containment for a Han entity, which
    has no word spaces) or ``prefix`` (every token, a long token by its 5-char prefix at a WORD START, a short
    token as a whole word or, v2.5, one of its closed Cyrillic inflected forms: :func:`_short_token_in`).
    ``wb`` False is the prototype's bare-substring rule (replay attribution only; Fable o3l1 r1 MINOR-1): its short
    tokens stay exact words.
    v2.9 (OI-1101): both sides are read through the stress fold (:func:`_unstress`), and a long all-Cyrillic token
    also matches one of its closed forms (:func:`_long_token_in`)."""
    if not ent or not hay:
        return None
    hay, ent = _unstress(hay), _unstress(ent)
    han = any(_is_han(c) for c in ent)
    if wb and not han:
        direct = _bounded_find(hay, ent) >= 0
    else:
        direct = ent in hay
    if direct or (_alnum(ent) and f" {_alnum(ent)} " in f" {_alnum(hay)} "):
        return "exact"
    toks = _tokens(ent)
    if toks and all(
        (_long_token_in(hay, t) if wb and not han else (t[:5] in hay))
        if len(t) >= _TOKEN_SHORT
        else (
            _short_token_in(hay, t)
            if wb and not han
            else (re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", hay) is not None)
        )
        for t in toks
    ):
        return "prefix"
    return None


def _ent_pos(hay: str, ent: str, wb: bool) -> tuple[int, int] | None:
    """Folded position of the entity's first EXACT occurrence (word-bounded unless Han or ``wb`` off)."""
    if not ent:
        return None
    if wb and not any(_is_han(c) for c in ent):
        at = _bounded_find(hay, ent)
        if at < 0:
            return None
        e = min(at + len(ent), len(hay))
        while e < len(hay) and not _edge_ok(hay, e - 1, e):  # cover an inflected form's whole word
            e += 1
        return at, e
    at = hay.find(ent)
    return None if at < 0 else (at, at + len(ent))


_HAN_CLASS = "\u4e00-\u9fff\u3400-\u4dbf"
_SCRIPT_RUN = re.compile(f"[{_HAN_CLASS}]+|[^\\W{_HAN_CLASS}]+")


def _hay_tokens(hay: str, f7: bool) -> list[tuple[str, int, int]]:
    """Word tokens of a folded haystack with their folded offsets; an ellipsis is a BREAK token (F7)."""
    out: list[tuple[str, int, int]] = []
    marks = [(m.start(), m.end()) for m in _ELLIPSIS.finditer(hay)] if f7 else []
    words = [(m.group(0), m.start(), m.end()) for m in _WORD.finditer(hay)]
    mi = 0
    for w in words:
        while mi < len(marks) and marks[mi][0] < w[1]:
            out.append((_BREAK, *marks[mi]))
            mi += 1
        out.append(w)
    out.extend((_BREAK, s, e) for s, e in marks[mi:])
    return out


#: An occurrence test of the fa rules (:func:`_mark_check`): ``(hay tokens, first hay token, run length, first value
#: token)`` -> may this run be placed. ``None`` (every chunk not read under the fa rules) = every run may.
RunCheck = Callable[[list[tuple[str, int, int]], int, int, int], bool]


def _find_run(
    toks: list[tuple[str, int, int]],
    want: list[str],
    start: int,
    ok: Callable[[int, int], bool] | None = None,
) -> int | None:
    n = len(want)
    for i in range(start, len(toks) - n + 1):
        if all(toks[i + k][0] == want[k] for k in range(n)) and (ok is None or ok(i, n)):
            return i
    return None


def _text_value(
    hay: str, vtext: str, f7: bool, han_runs: bool = True, ok: RunCheck | None = None
) -> tuple[bool, bool, tuple[int, int] | None]:
    """Text value as a WHOLE-TOKEN run (F7: ellipsis-spliced parts in order). Returns
    ``(found, truncated, folded_anchor)``. ``ok`` (fa rules only) may refuse an occurrence, and the search goes on
    to the next one; it is not consulted for a Han value."""
    parts = [p for p in (_ELLIPSIS.split(vtext) if f7 else [vtext]) if _alnum(p)]
    if not parts:
        return False, False, None
    if any(_is_han(c) for c in _alnum(vtext)):
        # Han (no word spaces): character-level containment WITHIN a \\w run; across runs (han_runs) the
        # hay's run boundaries must align with the value's own (a value never spans a space, a pipe or a
        # punctuation gap it does not itself carry — Fable o3l1 r1 MINOR-2)
        # word runs, split at a Latin / Han script change (a space there is typography: r2 MINOR-2)
        runs = [(m.group(0), m.start()) for m in _SCRIPT_RUN.finditer(hay)]
        cpos: list[int] = []
        if not han_runs:
            runs = [("".join(r for r, _ in runs), -1)]
            cpos = [i for i, c in enumerate(hay) if _WORD.match(c)]
        start_min, first, last = 0, None, None
        for p in parts:
            vr = _SCRIPT_RUN.findall(p) if han_runs else _WORD.findall(p)
            hit = None
            if not han_runs:
                flat = runs[0][0]
                want = "".join(vr)
                at = flat.find(want, start_min)
                if at >= 0:
                    hit = (cpos[at], cpos[at + len(want) - 1] + 1, at + len(want))
            else:
                n = len(vr)
                for k in range(len(runs) - n + 1):
                    rk, sk = runs[k]
                    if n == 1:
                        at = rk.find(vr[0], max(0, start_min - sk))
                        if at >= 0:
                            hit = (sk + at, sk + at + len(vr[0]), sk + at + len(vr[0]))
                    elif (
                        rk.endswith(vr[0])
                        and all(runs[k + q][0] == vr[q] for q in range(1, n - 1))
                        and runs[k + n - 1][0].startswith(vr[-1])
                    ):
                        a0 = sk + len(rk) - len(vr[0])
                        e0 = runs[k + n - 1][1] + len(vr[-1])
                        if a0 >= start_min:
                            hit = (a0, e0, e0)
                    if hit:
                        break
            if hit is None:
                return False, False, None
            first = hit[0] if first is None else first
            last = hit[1]
            start_min = hit[2]
        assert first is not None and last is not None
        return True, False, (first, last)
    toks = _hay_tokens(hay, f7)
    nh = " ".join(
        t for t, _, _ in toks
    )  # the joined haystack, F7 breaks kept (a run never spans one)
    pos, a, b, j0 = 0, None, None, 0
    for p in parts:
        want = _alnum(p).split(" ")
        check = None if ok is None else (lambda i, n, j0=j0: ok(toks, i, n, j0))
        at = _find_run(toks, want, pos, check)
        if at is None:
            # a run that only the occurrence test refused is not a truncation: the value is there, as a run, but
            # not as written (R-142-79's conflicting marks) -> value_text
            refused = check is not None and _find_run(toks, want, pos) is not None
            truncated = not refused and all(_alnum(q) in nh for q in parts)
            return False, truncated, None
        a = toks[at][1] if a is None else a
        b = toks[at + len(want) - 1][2]
        pos = at + len(want)
        j0 += len(want)
    assert a is not None and b is not None
    return True, False, (a, b)


def _numeric_value(
    hay: FoldedText, vnums: tuple[_Numeral, ...], rules: FoldRules = DEFAULT_RULES
) -> tuple[bool, tuple[int, int] | None]:
    """Every value numeral occurs in ``hay``; the anchor spans the first CLEAN occurrence of each (v2.10, F3 (b)), the
    first last-resort one when it has no clean one. Folded offsets; the source edges decide the glue (v2.11)."""
    hn = _text_numerals(hay, rules)
    spans = []
    for v in vnums:
        hits = _hits(v, hn)
        if not hits:
            return False, None
        hit = next((h for h in hits if not h.last_resort(v)), hits[0])
        spans.append((hit.s, hit.e))
    return True, (min(s for s, _ in spans), max(e for _, e in spans))


@dataclass(frozen=True)
class _Fields:
    vt: str
    vraw: str
    vnums: tuple[_Numeral, ...]
    vtext: str | None
    phrase: str | None  # a boolean's asserting phrase (folded)
    ent: str
    pol: str
    scopes: list[str]
    attr: str
    #: the UNFOLDED field the text matcher reads (value_raw, or a bare-truth boolean's attribute surface); None for a
    #: numeric value. Read only under the fa rules (the vowel-mark test and the joined view need the marks / the
    #: half-spaces the fold drops).
    vsrc: str | None = None
    #: the UNFOLDED entity surface (read only by the joined view's entity test, fa rules only)
    esrc: str = ""


def _read_fields(fields: Mapping, rules: FoldRules) -> _Fields:
    vt = str(fields.get("value_type") or "").lower()
    vraw = str(fields.get("value_raw") or "")
    vnums = _value_numerals(vraw, rules) if re.search(r"\d", vraw) else ()
    vtext = None if vnums else fold(vraw, rules=rules)
    vsrc = None if vnums else vraw
    phrase = None
    pol = str(fields.get("polarity") or "affirms").lower()
    if vt == "boolean" and not vnums:
        phrase = vtext
        tok = _alnum(vtext or "")
        if tok in _BARE_TRUTH:
            # a bare truth token asserts nothing by itself: the asserting phrase is the attribute
            vsrc = str(fields.get("attribute_surface") or "")
            phrase = fold(vsrc, rules=rules)
            if rules.boolean_phrase and tok in _FALSE_TOKENS:
                pol = "affirms" if pol == "negates" else "negates"
    scope = fields.get("scope")
    if not isinstance(scope, Mapping):
        scope = {}
    scopes = [fold(str(x), rules=rules) for x in scope.values() if str(x).strip()]
    return _Fields(
        vt=vt,
        vraw=vraw,
        vnums=vnums,
        vtext=vtext,
        phrase=phrase,
        ent=fold(str(fields.get("entity_surface") or ""), rules=rules),
        pol=pol,
        scopes=scopes,
        attr=str(fields.get("attribute_surface") or ""),
        vsrc=vsrc,
        esrc=str(fields.get("entity_surface") or ""),
    )


def _hit(
    f: _Fields, region: FoldedText, rules: FoldRules, ok: RunCheck | None = None
) -> tuple[bool, bool, tuple[int, int] | None]:
    """(found, truncated, folded value anchor) of the claim's VALUE in a folded region (v2.11: its FoldedText, so a
    numeral's glue is read on the source). ``ok`` (fa rules only) is the text matcher's occurrence test."""
    if f.vnums:
        found, anc = _numeric_value(region, f.vnums, rules)
        return found, False, anc
    hay = region.text
    if f.vt == "boolean":
        if not rules.boolean_phrase:  # the prototype's rule (replay attribution only)
            return (
                (bool(f.ent) and _ent_in(hay, f.ent, rules.entity_word_boundary) is not None),
                False,
                None,
            )
        return _text_value(hay, f.phrase or "", rules.f7_ellipsis_break, rules.han_run_boundary, ok)
    if not f.vtext:
        return False, False, None
    return _text_value(hay, f.vtext, rules.f7_ellipsis_break, rules.han_run_boundary, ok)


# ------------------------------------------------------------------- the two-view matcher (fa rules only)
#: Tatweel (U+0640): the fa fold deletes it and does not extend the letter before it over it, so a mark written after
#: it would belong to no letter (review 1, F-3).
_TATWEEL = "\u0640"

#: Controller decision FM-D2 (review 1, D-2; session 142): the marks that exclude one another on a letter - the three
#: short vowels, sukun and the three tanwin (U+064B ... U+0650, U+0652). A conflict needs two DIFFERENT marks of this
#: class on one letter; every other Arabic mark (shadda, hamza above / below, madda, superscript alef, the rest of
#: ``ARABIC_MN``) never conflicts with anything.
_MARK_EXCLUSIVE: frozenset[str] = frozenset("\u064b\u064c\u064d\u064e\u064f\u0650\u0652")


def _marks_at(ft: FoldedText, i: int) -> frozenset[str]:
    """The Arabic marks (``ARABIC_MN``) of folded character ``i``'s SOURCE. The rule, in one sentence: a source mark
    belongs to the LAST folded character of the source character before it when it follows that character directly
    or across a run of tatweel (with the marks of that run), and to no character otherwise (after a space, a separator
    either view deletes, a zero-width character, markup or a soft hyphen; a mark written as a presentation form, or
    inside a presentation-form letter, is not an ``ARABIC_MN`` mark and is not read). ``fold_text`` extends a
    character's source end over a mark that directly follows it; the tatweel scan below starts only at the LAST folded
    character of its source character (review 2, N-F1: all the letters of a character the fold expands, such as a
    lam-alef ligature, share one source end), so no source mark has two owners. Enumerated in group 7 of
    tests/unit/claims/test_support_fa_matcher.py and by the lane's matrix probe (kit/mark_matrix.py.txt)."""
    src, e = ft.source, ft.src_end[i]
    last = i + 1 == len(ft.text) or ft.src_start[i + 1] >= e
    if last and e < len(src) and src[e] == _TATWEEL:
        while e < len(src) and (src[e] == _TATWEEL or src[e] in ARABIC_MN):
            e += 1
    return frozenset(c for c in src[ft.src_start[i] : e] if c in ARABIC_MN)


def _mark_check(hay: FoldedText, val: FoldedText) -> RunCheck:
    """Rulings R-142-78 / R-142-79 (Farsi DESIGN section 2.2 step 3, explicit harakat), class-aware by controller
    decision FM-D2: an occurrence is REFUSED when one of its letters carries an EXCLUSIVE mark
    (:data:`_MARK_EXCLUSIVE`) in the source and the value's letter carries an exclusive mark the source letter LACKS.
    So a mark added to a letter with no exclusive mark (R-142-78, also beside a shadda or a hamza), a dropped mark, an
    equal mark and any non-exclusive mark do not refuse, for every mark :func:`_marks_at` reads; a mark it does not
    read (its limits) refuses nothing. Letters align one to one: the run's hay tokens equal the value's tokens in the
    fold.
    ``val`` is the value field folded under the same rules (its tokens are the matcher's tokens: ``fold`` only
    trims non-word characters at the edges)."""
    vtoks = [(m.start(), m.end()) for m in _WORD.finditer(val.text)]

    def ok(toks: list[tuple[str, int, int]], i: int, n: int, j0: int) -> bool:
        if j0 + n > len(vtoks):
            return False  # no alignment (never seen: the value's tokens ARE the run's): fail closed
        for k in range(n):
            _, hs, he = toks[i + k]
            vs, ve = vtoks[j0 + k]
            if he - hs != ve - vs:
                return False
            for d in range(he - hs):
                t = _marks_at(hay, hs + d) & _MARK_EXCLUSIVE
                if t and (_marks_at(val, vs + d) & _MARK_EXCLUSIVE) - t:
                    return False
        return True

    return ok


def _joined_needle(f: _Fields, rules: FoldRules, jrules: FoldRules) -> str | None:
    """The value as the JOINED view folds it, when the joined view may read it: a text value or a boolean's
    asserting phrase, of ONE part (no F7 ellipsis splice), with no Han character, and at least
    :data:`FA_JOIN_MIN_CHARS` word characters (R-142-82's floor). ``None`` otherwise."""
    if f.vnums or f.vsrc is None or (f.vt == "boolean" and not rules.boolean_phrase):
        return None
    j = fold(f.vsrc, rules=jrules)
    words = _WORD.findall(j)
    if not words or any(_is_han(c) for c in j):
        return None
    if rules.f7_ellipsis_break and len([p for p in _ELLIPSIS.split(j) if _alnum(p)]) != 1:
        return None
    if sum(len(w) for w in words) < FA_JOIN_MIN_CHARS:
        return None
    return j


def _joined_count(chunk_text: str, needle: str, jrules: FoldRules) -> int:
    """Uniqueness (R-142-82): how many whole-token runs of ``needle`` the chunk's JOINED view carries (marks are not
    read here: an occurrence the mark test would refuse still counts, so it can never make a twin look unique)."""
    toks = _hay_tokens(fold_text(chunk_text, rules=jrules).text, jrules.f7_ellipsis_break)
    want = _alnum(needle).split(" ")
    n = len(want)
    return sum(
        1 for i in range(len(toks) - n + 1) if all(toks[i + k][0] == want[k] for k in range(n))
    )


def _joined_entity(
    f: _Fields,
    view: SupportView,
    region: FoldedText,
    blocks: tuple[tuple[int, int], ...],
    header_cells: tuple[tuple[int, int], ...],
    jrules: FoldRules,
) -> str | None:
    """The entity test in the JOINED view, asked only when the first view finds the entity NOWHERE in the chunk:
    ``"local"`` (the candidate's unit, its locality blocks or its table header), ``"chunk"`` (elsewhere in the chunk:
    the binding is not local) or ``None``. The entity must carry :data:`FA_JOIN_MIN_CHARS` word characters (the same
    floor as the value; R-142-82). The section path counts as local, as in the first view (review 1, F-1: read
    from the view's unfolded ``section_src``)."""
    ent = fold(f.esrc, rules=jrules)
    if sum(len(w) for w in _WORD.findall(ent)) < FA_JOIN_MIN_CHARS:
        return None
    wb = jrules.entity_word_boundary
    local = [fold_text(region.source, rules=jrules).text]
    local += [fold_text(view.text[a:b], rules=jrules).text for a, b in blocks]
    local += [fold_text(view.text[a:b], rules=jrules).text for a, b in header_cells]
    if view.section_src:
        local.append(fold_text(view.section_src, rules=jrules).text)
    if any(_ent_in(h, ent, wb) is not None for h in local):
        return "local"
    return (
        "chunk" if _ent_in(fold_text(view.text, rules=jrules).text, ent, wb) is not None else None
    )


def _joined_hit(
    f: _Fields, needle: str, reg: FoldedText, jrules: FoldRules
) -> tuple[int, int] | None:
    """The joined view's value anchor in ``reg``, mapped back to ``reg``'s OWN (first-view) folded offsets, or
    ``None``. ``reg.source`` is re-folded under the joined rules; the vowel-mark test applies here as well."""
    reg2 = fold_text(reg.source, rules=jrules)
    assert f.vsrc is not None
    ok = _mark_check(reg2, fold_text(f.vsrc, rules=jrules)) if jrules.reads_marks() else None
    found, _, anc = _text_value(
        reg2.text, needle, jrules.f7_ellipsis_break, jrules.han_run_boundary, ok
    )
    if not found or anc is None:
        return None
    os_, oe = reg2.orig_span(*anc)
    fs, fe = reg.folded_pos(os_), reg.folded_pos(oe - 1) + 1
    return (fs, fe) if 0 <= fs < fe <= len(reg.text) else None


# ---------------------------------------------------------------------------------------- spans
_CLAUSE_PUNCT = frozenset(",;:.!?，；：。！？、")


def _strip(text: str, s: int, e: int) -> tuple[int, int]:
    while s < e and text[s].isspace():
        s += 1
    while e > s and text[e - 1].isspace():
        e -= 1
    return s, e


def _is_clause_punct(text: str, i: int) -> bool:
    if text[i] not in _CLAUSE_PUNCT:
        return False
    # a decimal / thousands separator between digits is not clause punctuation
    return not (0 < i < len(text) - 1 and text[i - 1].isdigit() and text[i + 1].isdigit())


def _cap_prose(text: str, s: int, e: int, a_s: int, a_e: int) -> tuple[tuple[int, int], str]:
    cs = s
    for i in range(a_s - 1, s - 1, -1):
        if _is_clause_punct(text, i):
            cs = i + 1
            break
    ce = e
    for i in range(a_e, e):
        if _is_clause_punct(text, i):
            ce = i + 1
            break
    cs, ce = _strip(text, cs, ce)
    if ce - cs <= SPAN_CAP and cs <= a_s and ce >= a_e:
        return (cs, ce), "clause"
    if a_e - a_s >= SPAN_CAP:
        return (a_s, a_e), "window"
    centre = (a_s + a_e) // 2
    ws = max(s, centre - SPAN_CAP // 2)
    we = min(e, ws + SPAN_CAP)
    ws = max(s, we - SPAN_CAP)
    ws, we = min(ws, a_s), max(we, a_e)
    # snap to token boundaries without ever cutting the value anchor
    if ws > s and not text[ws - 1].isspace():
        k = ws
        while k < a_s and not text[k].isspace():
            k += 1
        if k < a_s:
            ws = k
    if we < e and not text[we].isspace():
        k = we
        while k > a_e and not text[k - 1].isspace():
            k -= 1
        if k > a_e:
            we = k
    ws, we = _strip(text, ws, we)
    return (ws, we), "window"


def _cell_at(u: Unit, pos: int) -> int | None:
    return next((ci for ci, (a, b) in enumerate(u.cells) if a <= pos < b), None)


def _cap_row(text: str, u: Unit, a_s: int, a_e: int) -> tuple[tuple[int, int], str]:
    c0 = _cell_at(u, a_s)
    c1 = _cell_at(u, max(a_s, a_e - 1))
    if c0 is None or c1 is None:
        return _cap_prose(text, *_strip(text, u.s, u.e), a_s, a_e)
    first = _strip(text, *u.cells[0])
    vcell = _strip(text, u.cells[c0][0], u.cells[c1][1])
    seg = (min(first[0], vcell[0]), vcell[1])
    if seg[1] - seg[0] <= SPAN_CAP and first[0] < first[1]:
        return seg, "row_segment"
    if vcell[1] - vcell[0] <= SPAN_CAP:
        return vcell, "value_cell"
    # the value cell itself is over the cap: the prose rule inside the cell
    span, how = _cap_prose(text, *vcell, a_s, a_e)
    return span, f"value_cell_{how}"


# -------------------------------------------------------------------------------------- verdict
def _result(
    verdict: Verdict,
    reason: str,
    n_cand: int,
    *,
    missing: tuple[str, ...] = (),
    span: tuple[int, int] | None = None,
    anchors: tuple[Anchor, ...] = (),
    tier: str = "none",
    polarity_by: str | None = None,
) -> SupportResult:
    return SupportResult(
        verdict, reason, missing, span, anchors, tier, n_cand, polarity_by=polarity_by
    )


def _orig(ft: FoldedText, base: int, fs: int, fe: int) -> tuple[int, int]:
    a, b = ft.orig_span(fs, fe)
    return base + a, base + b


#: A candidate region: ``(first unit, extra units merged)``.
Cand = tuple[int, int]


# --------------------------------------------------------------------- the filed unit (v2.10, F1)
#: Characters the fold keeps that show nothing: a unit the located quote covers only with these is not filed.
_ZERO_WIDTH = frozenset("\u200b\u200c\u200d\u2060\ufeff")


def _shows(s: str) -> bool:
    """Whether a folded string holds a VISIBLE character: neither whitespace nor a zero-width format character."""
    return any(not c.isspace() and c not in _ZERO_WIDTH for c in s)


def _quote_span(
    view: SupportView, start: int | None, end: int | None, quote: str | None
) -> tuple[int, int] | None:
    """Where the model's quote stands in the chunk, or None. (a) At the model's offsets, when the text there equals the
    quote byte for byte or through the view's own FOLD; else (b) at the quote's UNIQUE occurrence in the folded chunk,
    only with token boundaries at both ends (v2.11, OI-1239: where the fold shows two word characters touching, the SOURCE
    decides, :func:`_mid_token`). The quote is compared with the SOURCE only, never with the claim (EVAL.03: never a bare
    ``==`` alone)."""
    if not isinstance(quote, str) or not quote.strip():
        return None
    text, rules = view.text, view.rules
    at = None
    if isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(text):
        if text[start:end] == quote:  # the common case (the unit-indexed extractor): no fold needed
            return start, end
        at = (start, end)
    fq = fold(quote, rules=rules)
    if not fq:  # punctuation or markup alone: two empty folds are no match
        return None
    if at is not None and fold(text[at[0] : at[1]], rules=rules) == fq:
        return at
    ft = view.folded
    hay = ft.text
    i = hay.find(fq)
    if i < 0 or hay.find(fq, i + 1) >= 0:
        return None
    j = i + len(fq)
    # v2.11 (OI-1239, D-2279): an edge where the fold shows two word characters touching is refused only where the SOURCE
    # joins them too (:func:`_source_joins`): a glyph the fold deletes or expands between them parts them; a cut inside
    # one source character's fold (a ligature, U+2116 -> "no") does not. The fold's own separators stand.
    if _mid_token(ft, i) or _mid_token(ft, j):
        return None
    return ft.orig_span(i, j)


def _mid_token(ft: FoldedText, k: int) -> bool:
    """v2.11 (OI-1239, D-2279): whether folded offset ``k`` falls inside a token: a word character (a letter, a digit or
    ``_``) on both sides in the fold, and the source joins them (:func:`_source_joins`)."""
    t = ft.text
    return (
        0 < k < len(t)
        and (t[k - 1].isalnum() or t[k - 1] == "_")
        and (t[k].isalnum() or t[k] == "_")
        and _source_joins(ft, k)
    )


@dataclass(frozen=True)
class _Filing:
    """The model's filing of one claim, read off its span: ``units`` = the locality units the located quote stands on (in
    order; empty = not located), ``span`` = the chunk-local distance reference of the tie-break: the located quote, else
    the one character at the model's ``char_start``, else None (no hint)."""

    units: tuple[int, ...] = ()
    span: tuple[int, int] | None = None

    def holds(self, c: Cand) -> bool:
        """The candidate lies WHOLLY on filed units."""
        return all(k in self.units for k in range(c[0], c[0] + c[1] + 1))

    def touches(self, c: Cand) -> bool:
        """The candidate, all its joined units counted, CONTAINS a filed unit."""
        return any(k in self.units for k in range(c[0], c[0] + c[1] + 1))


def _locate(view: SupportView, start: int | None, end: int | None, quote: str | None) -> _Filing:
    """The units the model filed the claim under. A unit is filed when the located quote covers a visible character of
    it (:func:`_shows`, after the fold: a quote of markup alone, which the fold deletes, files nothing)."""
    loc = _quote_span(view, start, end, quote)
    units: list[int] = []
    if loc is not None:
        for k, u in enumerate(view.units):
            a, b = max(u.s, loc[0]), min(u.e, loc[1])
            if a >= b:
                continue
            s, e = _strip(view.text, u.s, u.e)
            covered = view.ufold[k] if a <= s and e <= b else view.sub(a, b)
            if _shows(covered.text):
                units.append(k)
    if loc is not None and units:
        return _Filing(tuple(units), loc)
    return _Filing((), (start, start + 1) if isinstance(start, int) else None)


# ------------------------------------------------------------------------------ the candidate search
@dataclass(frozen=True)
class _Search:
    """Every candidate region that holds the claim's VALUE, with what reading one needs."""

    f: _Fields
    cands: list[Cand]
    regions: dict[Cand, FoldedText]
    joined: dict[Cand, tuple[int, int]]  # the joined view's value anchors (fa rules only)
    hit: Callable[[FoldedText], tuple[bool, bool, tuple[int, int] | None]]
    truncated: bool
    #: v2.15: a denying fact with no negation on its unit misses "polarity" (PARTIAL) instead of being refused
    unworded: bool = False


def _find(view: SupportView, fields: Mapping, only_unit: int | None) -> _Search:
    rules = view.rules
    f = _read_fields(fields, rules)
    units = view.units
    cands: list[Cand] = []
    regions: dict[Cand, FoldedText] = {}
    trunc_any = False
    # the fa rules' vowel-mark test (R-142-79) — None for every other chunk, which keeps the matcher as it was
    vfold = fold_text(f.vsrc, rules=rules) if rules.reads_marks() and f.vsrc is not None else None

    def hit(reg: FoldedText) -> tuple[bool, bool, tuple[int, int] | None]:
        return _hit(f, reg, rules, None if vfold is None else _mark_check(reg, vfold))

    if only_unit is not None:
        ok, tr, _ = hit(view.ufold[only_unit])
        trunc_any = tr
        if ok:
            cands.append((only_unit, 0))
            regions[(only_unit, 0)] = view.ufold[only_unit]
    else:
        for k, uf in enumerate(view.ufold):
            ok, tr, _ = hit(uf)
            trunc_any |= tr
            if ok:
                cands.append((k, 0))
                regions[(k, 0)] = uf
        if not cands:
            for j in range(1, MAX_MERGE + 1):
                for k in range(len(units) - j):
                    reg = view.sub(units[k].s, units[k + j].e)
                    ok, _, _ = hit(reg)
                    if ok:
                        cands.append((k, j))
                        regions[(k, j)] = reg
                if cands:
                    break
    # R-142-49 effect 3 — the SECOND view (fa rules only): asked only when the first view placed the value NOWHERE
    # (no unit, no merge), so a value the first view places keeps its ANCHOR (not always its verdict: the entity test
    # below may still read the joined view); R-142-82's floor and uniqueness fence it
    joined: dict[tuple[int, int], tuple[int, int]] = {}
    jrules = rules.joined_view()
    needle = _joined_needle(f, rules, jrules) if jrules is not None and not cands else None
    if jrules is not None and needle is not None and _joined_count(view.text, needle, jrules) == 1:
        if only_unit is not None:
            anc2 = _joined_hit(f, needle, view.ufold[only_unit], jrules)
            if anc2 is not None:
                cands.append((only_unit, 0))
                regions[(only_unit, 0)] = view.ufold[only_unit]
                joined[(only_unit, 0)] = anc2
        else:
            for k, uf in enumerate(view.ufold):
                anc2 = _joined_hit(f, needle, uf, jrules)
                if anc2 is not None:
                    cands.append((k, 0))
                    regions[(k, 0)] = uf
                    joined[(k, 0)] = anc2
            if not cands:
                for j in range(1, MAX_MERGE + 1):
                    for k in range(len(units) - j):
                        reg = view.sub(units[k].s, units[k + j].e)
                        anc2 = _joined_hit(f, needle, reg, jrules)
                        if anc2 is not None:
                            cands.append((k, j))
                            regions[(k, j)] = reg
                            joined[(k, j)] = anc2
                    if cands:
                        break
    return _Search(f, cands, regions, joined, hit, trunc_any)


def _no_value(view: SupportView, s: _Search) -> SupportResult:
    """No unit (or merge of units) holds the value."""
    f, rules = s.f, view.rules
    wb = rules.entity_word_boundary
    # a NUMERIC value absent is HARD; a boolean's asserting phrase absent is HARD; a TEXT value absent
    # is NO_READING (the judge-eligible residual, R-122-14's semantic final option)
    if f.vnums:
        return _result(Verdict.UNSUPPORTED, "value_numeric", 0)
    if f.vt == "boolean":
        # Fable o3l1 r1 MAJOR-2 (controller decision): a boolean whose asserting phrase is not found
        # VERBATIM but whose entity IS in the chunk (or its section path) is a paraphrase question for the
        # judge — NO_READING(value_boolean_paraphrase); it stays HARD when the entity is absent
        # (value_boolean) or a negating claim has no cue anywhere in the chunk (polarity)
        ent_here = bool(f.ent) and (
            _ent_in(view.folded.text, f.ent, wb) is not None
            or (bool(view.section) and _ent_in(view.section, f.ent, wb) is not None)
        )
        if rules.boolean_phrase and ent_here:
            # v2.12 (OI-1249): numbering is no cue (read_cues)
            if f.pol == "negates" and not read_cues(view.folded, rules):
                return _result(Verdict.UNSUPPORTED, "polarity", 0)
            return _result(Verdict.NO_READING, "value_boolean_paraphrase", 0)
        return _result(Verdict.UNSUPPORTED, "value_boolean", 0)
    reason = "value_text_truncated" if s.truncated else "value_text"
    return _result(Verdict.NO_READING, reason, 0)


def _context(view: SupportView, s: _Search, c: Cand) -> tuple[str, str, str, Unit]:
    """``(the folded region, its locality, its table header, its first unit)`` of a candidate."""
    k, j = c
    u = view.units[k]
    hdr = " | ".join(view.sub(a, b).text for a, b in u.header_cells) if u.table else ""
    return s.regions[c].text, view.locality(k, j), hdr, u


def _rank_key(view: SupportView, s: _Search, c: Cand, filing: _Filing) -> tuple[int, ...]:
    """The search's order (least first): the evidence score, the merged units, a CLEAN value occurrence before a
    last-resort one (F3 (b)), then the model's filing (v2.10, F2): a candidate that CONTAINS a filed unit, the gap to the
    located quote, at-or-after it first; then the unit index. The gap is 0 only for a candidate that contains a filed
    unit: one that merely TOUCHES it is at 1 or more (else the pair of units before the filed one ties with the pair that
    holds a value cut over two lines). With no located quote the gap is read to the model's ``char_start``; with no hint
    the filing terms are constant."""
    f, wb = s.f, view.rules.entity_word_boundary
    unit_f, para, hdr, u = _context(view, s, c)
    sc = 0
    if f.ent and _ent_in(unit_f, f.ent, wb):
        sc += 2
    elif f.ent and (_ent_in(para, f.ent, wb) or _ent_in(hdr, f.ent, wb)):
        sc += 1
    sc += sum(1 for x in f.scopes if x and (x in unit_f or x in hdr))
    last_resort = 0
    if any(v.bare_integer for v in f.vnums):
        hn = _text_numerals(s.regions[c], view.rules)
        for v in f.vnums:
            hits = _hits(v, hn)
            if hits and all(h.last_resort(v) for h in hits):
                last_resort = 1
    if filing.span is None:
        return (-sc, c[1], last_resort, 0, 0, 0, c[0])
    contains = filing.touches(c)
    gap = 0
    if not contains:
        gap = max(0, u.s - filing.span[1], filing.span[0] - view.units[c[0] + c[1]].e)
        gap += 1 if filing.units else 0
    after = u.s >= filing.span[0]
    return (-sc, c[1], last_resort, 0 if contains else 1, gap, 0 if after else 1, c[0])


def _read(view: SupportView, s: _Search, best: Cand) -> SupportResult:
    """The field tests of ONE candidate: its own verdict, span and anchors."""
    rules = view.rules
    wb = rules.entity_word_boundary
    f, units = s.f, view.units
    jrules = rules.joined_view()
    n_cand = len(s.cands)
    unit_f, para, hdr, u = _context(view, s, best)
    region = s.regions[best]
    base = u.s
    end_unit = units[best[0] + best[1]]

    # VALUE ANCHOR (always present on a stored verdict)
    fanc = s.joined[best] if best in s.joined else s.hit(region)[2]
    if fanc is not None:
        va = _orig(region, base, *fanc)
    else:  # boolean under the prototype rule (attribution runs only): the whole region
        va = _strip(view.text, u.s, end_unit.e)
    anchors: list[Anchor] = [Anchor("value", *va)]

    missing: list[str] = []
    # ENTITY: unit / locality / table header / section = local; elsewhere in the chunk = non-local
    loc = (
        _ent_in(unit_f, f.ent, wb)
        or _ent_in(para, f.ent, wb)
        or _ent_in(hdr, f.ent, wb)
        or (_ent_in(view.section, f.ent, wb) if view.section else None)
    )
    if loc is None:
        # R-142-49 effect 3: an entity the first view finds NOWHERE is tried in the joined view (fa rules only)
        jloc = None
        if jrules is not None and f.ent and _ent_in(view.folded.text, f.ent, wb) is None:
            bi = view.blocks.index((u.ps, u.pe))
            bj = view.blocks.index((end_unit.ps, end_unit.pe))
            jloc = _joined_entity(
                f, view, region, view.blocks[max(0, bi - 1) : bj + 1], u.header_cells, jrules
            )
            if jloc is None:
                return _result(Verdict.UNSUPPORTED, "entity", n_cand, anchors=tuple(anchors))
        elif _ent_in(view.folded.text, f.ent, wb) is None:
            return _result(Verdict.UNSUPPORTED, "entity", n_cand, anchors=tuple(anchors))
        if jloc != "local":
            missing.append("attribute")  # the binding is not local
    epos = _ent_pos(unit_f, f.ent, wb)
    if epos is not None:
        anchors.append(Anchor("entity", *_orig(region, base, *epos)))
    # POLARITY (asymmetric): negates needs a cue in the unit; affirms with a cue just before the value. v2.12 (OI-1249):
    # the cues as the judge's post-check reads them, numbering left out (read_cues; the text after the region for T2)
    cues = read_cues(region, rules, view.text[end_unit.e : end_unit.e + 8])
    # booleans (r2 MAJOR-2, controller shape): a cue INSIDE the asserting phrase means the phrase states its own
    # polarity ("not supported"); any OTHER cue in the unit, anywhere, makes an affirming boolean PARTIAL(polarity)
    # — advisory + judge-eligible, never HARD. HARD polarity stays: a negating claim with no cue (below).
    bool_phrase = f.vt == "boolean" and not f.vnums and fanc is not None and rules.boolean_phrase
    own = [c for c in cues if bool_phrase and fanc is not None and fanc[0] <= c[0] < fanc[1]]
    other = [c for c in cues if c not in own]
    # R-147-15: the cues that count against an AFFIRMING claim (every cue but its own phrase's, unless the five
    # languages' narrower refusal applies: governing_cues). A negating claim still reads every cue of the unit.
    aff = (
        other
        if f.pol == "negates"
        else governing_cues(region, other, f, rules, [fanc] if fanc else None)
    )
    # v2.13 (OI-1255, D-2428): a negating claim with no cue on its unit is satisfied by an ADMITTED negation-lexicon hit
    # (lexical_negation: the chunk label's lexicon, the value anchor placed here), which then is its cue anchor and is
    # named on the record (polarity_by); else HARD polarity, as before. Satisfy-only: never read for an affirming claim.
    polarity_by: str | None = None
    if own and f.pol != "negates":
        if aff:
            missing.append("polarity")
            anchors.append(Anchor("cue", *_orig(region, base, *aff[0])))
    elif f.pol == "negates" and not cues:
        lx = lexical_negation(region, view.lex, f, rules, [fanc] if fanc is not None else [])
        if lx is not None:
            anchors.append(Anchor("cue", *_orig(region, base, lx.s, lx.e)))
            polarity_by = lx.by
        elif s.unworded:
            missing.append("polarity")
        else:
            return _result(Verdict.UNSUPPORTED, "polarity", n_cand, anchors=tuple(anchors))
    elif f.pol == "negates":
        cs_, ce_ = cues[0]
        anchors.append(Anchor("cue", *_orig(region, base, cs_, ce_)))
    elif bool_phrase and aff:
        missing.append("polarity")
        anchors.append(Anchor("cue", *_orig(region, base, *aff[0])))
    elif aff and f.vnums:
        unit_nums = _text_numerals(region, rules)
        vpos = [n.s for n in unit_nums if any(n.matches(v) for v in f.vnums)]
        near = [c for c in aff if any(0 <= vp - c[0] <= NEG_CUE_WINDOW for vp in vpos)]
        if near:
            missing.append("polarity")
            anchors.append(Anchor("cue", *_orig(region, base, *near[0])))
    # UNIT: the verbatim non-numeric remainder of value_raw in the unit / table header / section
    if f.vnums:
        rem = re.findall(r"[^\W\d_]+", fold(f.vraw, rules=rules))
        near_words = set(re.findall(r"[^\W\d_]+", unit_f + " " + hdr + " " + view.section))
        if rem and not all(
            t in near_words or (len(t) >= 6 and any(x.startswith(t[:5]) for x in near_words))
            for t in rem
        ):
            missing.append("unit")
        elif rem and fanc is not None:
            um = re.search(r"(?<!\w)" + re.escape(rem[0]) + r"(?!\w)", unit_f[fanc[1] :])
            if um:
                at = fanc[1] + um.start()
                anchors.append(Anchor("unit", *_orig(region, base, at, at + len(rem[0]))))
    # the value's cell / column header (tables)
    vcol = None
    if u.table and u.header_cells and f.vnums and best[1] == 0:
        for ci, (a, b) in enumerate(u.cells):
            cell = _text_numerals(view.sub(a, b), rules)
            if any(_hits(v, cell) for v in f.vnums):
                vcol = ci
                break
    # SCOPE: each scope value in the locality / section; in a table only the VALUE's column header,
    # the row itself and the section (a year found only under another column is a miss)
    for sv in f.scopes:
        if u.table and best[1] == 0:
            colhdr = ""
            if vcol is not None and vcol < len(u.header_cells):
                colhdr = view.sub(*u.header_cells[vcol]).text
            hay = (
                unit_f + " " + colhdr + " " + view.section + ("" if u.header_cells else " " + para)
            )
        else:
            hay = para + " " + unit_f + " " + view.section
        if sv not in hay:
            missing.append("scope")
            break
        if sv and sv in unit_f:
            at = unit_f.index(sv)
            anchors.append(Anchor("scope", *_orig(region, base, at, at + len(sv))))
    if u.table and not u.header_ok:
        missing.append("table_header_missing")
    # COLUMN BINDING (Q6): in a headed table the VALUE's column header must carry the attribute, a scope
    # value or the entity (token, 5-char prefix); else the cell's meaning is unbound
    if vcol is not None and vcol < len(u.header_cells):
        want: set[str] = set()
        for x in [f.attr, f.ent, *f.scopes]:
            want |= {t[:5] for t in _tokens(fold(x, rules=rules))}
        hcell = u.header_cells[vcol]
        have = {t[:5] for t in _tokens(view.sub(*hcell).text)}
        if not (want & have):
            missing.append("column_binding")
        h = _strip(view.text, *hcell)
        if h[0] < h[1]:
            anchors.append(Anchor("header", *h))
    if u.table and best[1] == 0 and u.cells:
        rl = _strip(view.text, *u.cells[0])
        if rl[0] < rl[1] and not (rl[0] <= va[0] < rl[1]):
            anchors.append(Anchor("row_label", *rl))

    # SPAN (Q2): the unit(s) holding the value anchor, capped
    s0, e0 = _strip(view.text, u.s, end_unit.e)
    tier = u.kind if best[1] == 0 else f"merged{best[1]}"
    if e0 - s0 > SPAN_CAP:
        if u.table and best[1] == 0:
            (s0, e0), cap = _cap_row(view.text, u, *va)
        else:
            (s0, e0), cap = _cap_prose(view.text, s0, e0, *va)
        tier = f"{tier}+{cap}"
    span = (s0, e0)
    _check_span(view.text, span, va)
    miss = tuple(sorted(set(missing)))
    order = {r: i for i, r in enumerate(ANCHOR_ROLES)}
    anc = tuple(sorted(set(anchors), key=lambda a: (order[a.role], a.cs, a.ce)))
    if miss:
        return _result(
            Verdict.PARTIAL,
            ",".join(miss),
            n_cand,
            missing=miss,
            span=span,
            anchors=anc,
            tier=tier,
            polarity_by=polarity_by,
        )
    return _result(
        Verdict.SUPPORTED, "", n_cand, span=span, anchors=anc, tier=tier, polarity_by=polarity_by
    )


def _check_span(text: str, span: tuple[int, int], va: tuple[int, int]) -> None:
    """Invariant 1 on the CHUNK frame with the UNCHANGED ground_claim; a failure is a code defect.

    On the chunk frame the equality half is true by construction (the quote IS ``text[cs:ce]``): what this
    can catch is an out-of-bounds, empty or whitespace-only span and a value anchor outside the span. It is
    NOT the canon-frame proof — the caller (the extract stage) runs ground_claim on CANON after
    to_canonical_span, as today (Fable o3l1 r1 MINOR-4)."""
    cs, ce = span
    quote = text[cs:ce] if 0 <= cs <= ce <= len(text) else ""
    if not quote.strip() or not ground_claim(text, cs, ce, quote):
        raise SupportSpanError(f"span {span} does not ground on the chunk frame")
    if not (cs <= va[0] < va[1] <= ce):
        raise SupportSpanError(f"value anchor {va} outside span {span}")


def _decide(
    view: SupportView, s: _Search, filing: _Filing
) -> tuple[SupportResult, SupportResult | None]:
    """F1: ``(the claim's result, the filed unit's own reading or None)``. The search's best candidate S decides unless a
    candidate lies wholly on filed units; then that one, Q, is read first."""
    ranked = sorted(s.cands, key=lambda c: _rank_key(view, s, c, filing))
    on_filed = next((c for c in ranked if filing.units and filing.holds(c)), None)
    if on_filed is None:
        return _read(view, s, ranked[0]), None
    q = _read(view, s, on_filed)
    if not q.stored:
        return (q if ranked[0] == on_filed else _read(view, s, ranked[0])), q
    filed = dataclasses.replace(q, anchor_by="filed")
    if q.verdict == Verdict.SUPPORTED or ranked[0] == on_filed:
        return filed, q
    r = _read(view, s, ranked[0])
    if r.verdict != Verdict.SUPPORTED:
        return filed, q
    if VALUE_SIDE_MISSING & set(q.missing):  # rule (i): the value side is not on the filed unit
        return r, q
    assert r.span is not None
    return (  # rule (ii): only context is missing there; the chunk's verdict, read on the search's unit
        dataclasses.replace(
            filed,
            verdict=Verdict.SUPPORTED,
            reason="",
            missing=(),
            verdict_by="chunk",
            evidence=Evidence(r.span, r.anchors),
            # v2.13 (REVIEW-V213-code m-2): the verdict is the search's unit's; when ITS polarity was satisfied by a
            # lexicon entry (the filed unit read a cue), the record names that entry too (CLM.19: found by polarity_by)
            polarity_by=filed.polarity_by or r.polarity_by,
        ),
        q,
    )


def validate(
    view: SupportView,
    fields: Mapping,
    *,
    hint_start: int | None = None,
    hint_end: int | None = None,
    hint_quote: str | None = None,
    unworded: bool = False,
) -> SupportResult:
    """The support verdict of one claim (``fields``: the claim's model fields — entity_surface,
    attribute_surface, value_raw, value_type, polarity, scope) against its chunk's view.

    The HINT is the model's filing: its chunk-local ``char_start`` / ``char_end`` and its quote (all optional; the sibling
    retry passes none). v2.10 (OI-1231; DESIGN-OI1231-r2 section 2):

    * the candidates lying wholly on the FILED unit(s) are read first (Q). SUPPORTED there: that is the citation and the
      verdict. Not stored there (no candidate, UNSUPPORTED, NO_READING): the chunk-wide search decides.
    * Q is PARTIAL and the search reads SUPPORTED on another unit: (i) Q misses a value-side field
      (:data:`VALUE_SIDE_MISSING`) -> the search decides everything; (ii) Q misses context only
      (:data:`CONTEXT_MISSING`) -> Q's citation with the chunk's verdict (``verdict_by`` = "chunk", the search's unit kept
      as ``evidence``). Otherwise Q stands, PARTIAL.

    "The chunk's verdict" is the verdict of the search's BEST unit, never "some unit reads SUPPORTED".

    W1-7 (OI-1132): a view whose rules read R-FA-SB (``support_folds.FA_SB_RULES``, the safe form's second reading
    only) is validated with the rule on for this call; every other view reads today's code.

    v2.15 (OI-1255): ``unworded`` sets the negation test apart (a denying fact with no negation on its unit reads
    PARTIAL(polarity)): the SECOND reading of a claim refused for exactly that, whose result only :func:`demote` stores."""
    if view.rules.reads_script_boundary():
        with script_boundary_reading():
            return _validate(view, fields, hint_start, hint_end, hint_quote, unworded)
    return _validate(view, fields, hint_start, hint_end, hint_quote, unworded)


def line_reading(view: SupportView, line: int) -> SupportResult | None:
    """v2.15 (OI-1255): the line (a :func:`lines` index) the residual judge read a denying claim on, as the result
    :func:`demote` stores: the stripped line is the span AND the value anchor (a paraphrase has no word-for-word value, as
    for a promoted NO_READING), and the negation is what is missing. None for a line over the span cap."""
    u = view.units[line]
    span = _strip(view.text, u.s, u.e)
    if span[1] - span[0] > SPAN_CAP:
        return None
    _check_span(view.text, span, span)
    return SupportResult(
        Verdict.PARTIAL,
        "polarity",
        ("polarity",),
        span,
        (Anchor("value", *span),),
        f"judge:{u.kind}",
        0,
        anchor_by="judge_line",
    )


def _validate(
    view: SupportView,
    fields: Mapping,
    hint_start: int | None,
    hint_end: int | None,
    hint_quote: str | None,
    unworded: bool,
) -> SupportResult:
    s = dataclasses.replace(_find(view, fields, None), unworded=unworded)
    filing = _locate(view, hint_start, hint_end, hint_quote)
    res, q = _decide(view, s, filing) if s.cands else (_no_value(view, s), None)
    if not filing.units:
        return res
    first, last = view.units[filing.units[0]], view.units[filing.units[-1]]
    return dataclasses.replace(
        res,
        filed=_strip(view.text, first.s, last.e),
        filed_holds_value=q is not None,
        filed_verdict=q.verdict if q is not None else None,
        filed_missing=q.missing if q is not None else (),
    )


def revalidate_on_line(view: SupportView, fields: Mapping, line: int) -> SupportResult:
    """The judge path (S9): the same field tests restricted to ONE line of :func:`lines`. W1-7: a boundary view (never
    handed to the judge by production) reads R-FA-SB here too, as in :func:`validate`."""
    if not 0 <= line < len(view.units):
        raise IndexError(f"line {line} out of range (0..{len(view.units) - 1})")
    if view.rules.reads_script_boundary():
        with script_boundary_reading():
            s = _find(view, fields, line)
            return _read(view, s, s.cands[0]) if s.cands else _no_value(view, s)
    s = _find(view, fields, line)
    return _read(view, s, s.cands[0]) if s.cands else _no_value(view, s)
