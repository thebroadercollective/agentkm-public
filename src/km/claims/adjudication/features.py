"""Deterministic pair features for the machine-adjudication plane (Package 4, plan §2.2).

PURE and model-free by construction. Two callers depend on that:

* **Tier 1** (plan §5.1) uses these features to admit a merge for model CONFIRMATION.
* **Tier 3** uses them as REJECT-SIDE FLOORS: an LLM reject on a pair with name equality,
  shared identifiers or a non-trivial alias intersection is overridden to abstain. That
  is the OI-173 lesson applied to the new trusted reject verdict — and it only works if
  no floor can be talked out of firing by the model.

``features.py`` is deliberately importable by ``resolve``/``relate`` for a future
deterministic-features-only stamp at mint (MJ-4). It is NOT wired at mint in this
package, and no synchronous model call may ever be added to a mint transaction.

``normalize_name`` is a PORT of ``eval/tools/dev_adjudicate.py``'s function; the v1 tool
keeps its own copy because it is frozen (its committed session-22 evidence must stay
reproducible against the code that produced it).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from km.claims.decide import member_of_parent_reason
from km.claims.entity_lint import is_fragment_name
from km.claims.translit import (
    _surname_ending_variants,
    has_cyrillic,
    name_forms,
    romanised_name,
    translit_variants,
)

_PUNCT_RE = re.compile(r"[^\w\s]+", flags=re.UNICODE)
_WS_RE = re.compile(r"[\s_\-]+")

#: An alias must survive normalization at this length to count as evidence of identity.
#: Two-character alias collisions ("ab", "II") are noise, and a floor built on noise
#: abstains on everything, which is its own failure mode.
MIN_ALIAS_LEN = 3

#: The two statuses ``merge_entities`` will fold (``src/km/claims/merge.py``: anything else
#: raises "must be live"). Named here so the plane's Tier-0 block and the merge operation
#: agree on one definition of live rather than each spelling it.
LIVE_STATUSES: frozenset[str] = frozenset({"active", "provisional"})


def normalize_name(name: str | None) -> str:
    """Fold a canonical name to a comparison key.

    Case-, punctuation-, whitespace-, hyphen- and underscore-insensitive, with Cyrillic
    romanized through GOST 7.79-B so a Cyrillic name compares equal to its romanisation
    (``команды`` == ``komandy``).

    Deliberately does NOT strip parentheticals or numeric suffixes: ``Ethyldichloroarsine``
    and ``Ethyldichloroarsine (ED)`` stay DIFFERENT, and so do ``Lewisite 2`` /
    ``Lewisite (L)`` — collapsing those is exactly the false-merge class invariant 4
    forbids.
    """
    if not name:
        return ""
    from km.claims.translit import gost_779b

    s = unicodedata.normalize("NFKC", name)
    if has_cyrillic(s):
        s = gost_779b(s)
    s = s.casefold()
    s = _PUNCT_RE.sub(" ", s)
    s = _WS_RE.sub(" ", s)
    return s.strip()


#: F2 payload disclosure (session-42 plan §1, amendment MF-6): how many tokens either
#: disclosed list may carry, and how long a single disclosed token may be. The lists are
#: the pair's OWN name tokens — already present verbatim in the payload — but a payload key
#: is never a channel for an unbounded surface, so both dimensions are capped. 6 matches
#: the alias cap ``_side_payload`` already applies.
MAX_DISCLOSED_TOKENS = 6
DISCLOSED_TOKEN_MAX_LEN = 40


@dataclass(frozen=True)
class SideFacts:
    """One side of a candidate pair — exactly the registry columns the features need.

    A plain data carrier so the features can be computed from a live row, from a review
    item's snapshot, or from the reset-survivable exported gold (plan §3.4) with no DB.
    """

    entity_id: str
    canonical_name: str
    entity_class: str
    entity_type: str
    status: str
    claim_count: int = 0
    aliases: Sequence[str] = ()
    identifiers: Mapping[str, Any] = field(default_factory=dict)

    @property
    def compared_name(self) -> str:
        """The name in its GOST romanisation where it is Cyrillic (OI-1395): what the rules that read a name's letters
        read when the store held that form."""
        return romanised_name(self.canonical_name)


@dataclass(frozen=True)
class PairFeatures:
    """Immutable — this is evidence a decision is justified by, not scratch state."""

    #: Normalized or translit-variant equality, EXCLUDING surname-ending-only matches.
    name_equal: bool
    #: Equality that needed the translit variant set (i.e. not a direct normalized match).
    translit_variant_hit: bool
    #: The ONLY thing joining the two names is a surname-ending spelling variant. That is a
    #: blocking-probe broadening, never identity (Package 2 MF-3) — and never a floor.
    surname_ending_only: bool
    #: Non-trivial shared aliases (normalized, >= MIN_ALIAS_LEN), sorted.
    alias_intersection: tuple[str, ...]
    #: Shared ``scheme:value`` identifiers, sorted. Scheme-only agreement is NOT overlap.
    identifier_overlap: tuple[str, ...]
    #: The subset of :attr:`identifier_overlap` whose VALUE is a proper, token-boundary
    #: prefix of either side's own canonical name — i.e. the identifier is a truncation of
    #: a longer, version- or variant-bearing designator and cannot separate that entity
    #: from its siblings (OI-230). Reported, never silently dropped: the Tier-3 reject
    #: floor still keys on the raw overlap.
    identifier_overlap_truncated: tuple[str, ...]
    same_class: bool
    type_compatible: bool
    left_claims: int
    right_claims: int
    combined_claims: int
    self_pair: bool
    left_active: bool
    right_active: bool
    both_provisional: bool
    #: LIVE, not merely non-active. ``merge_entities`` folds only ``active``/``provisional``
    #: sides (``src/km/claims/merge.py``); anything else is a tombstone or a retired row.
    #: Kept distinct from ``both_provisional``, which is TRUE for a merged side too — the
    #: Tier-0 "either side not live" block cannot be expressed without this.
    left_live: bool = True
    right_live: bool = True
    #: Sides ("left"/"right") whose canonical name reads as a TRUNCATED mention — it ends
    #: on a bare function word (``km.claims.entity_lint.is_fragment_name``). Consumed by
    #: the ``M8_fragment_name`` merge guard and disclosed in the model payload
    #: (D-IMPL-197 (a)(1); cert-1 nonsignal FM #4 was ``'Pervy`j zapusk rakety` s '``).
    fragment_name: tuple[str, ...] = ()
    #: Sides carrying ZERO claims whose identity is corroborated by NEITHER name equality
    #: NOR a shared alias — a bare descriptive phrase. Consumed by the
    #: ``M9_identifier_only_descriptive`` merge guard (D-IMPL-197 (a)(2); cert-1 FM #7
    #: merged ``ACM-R5`` onto the 0-claim phrase ``zmeepodobny`j robot`` on a part_no).
    descriptive_side: tuple[str, ...] = ()
    #: OI-604 / R-122-18 / R-126-5: SOME form pair (canonical + aliases on each side; OI-654 —
    #: was the two canonical names only) differs by ONE inserted designator run
    #: (a numbered member vs its unnumbered parent, either direction) —
    #: ``km.claims.decide.member_of_parent_reason``, the row-1 rule read directly (never through
    #: the resolver lever). Consumed ONLY by the ``M10_member_of_parent`` merge guard; NOT
    #: disclosed in the model payload (the payload, and so the certified prompt input, is
    #: unchanged).
    member_of_parent: bool = False

    @property
    def identifier_identity(self) -> tuple[str, ...]:
        """Overlap keys that carry deterministic IDENTITY power (OI-230).

        ``identifier_overlap`` minus the truncated stems. This — not the raw overlap — is
        what Tier 1 may found a deterministic merge on. The two are deliberately separate
        attributes so the Tier-3 reject floor keeps firing on the WHOLE overlap: a weak
        identifier is still a reason to route a reject to a human (AD-3), it is just not a
        reason to merge.
        """
        truncated = set(self.identifier_overlap_truncated)
        return tuple(k for k in self.identifier_overlap if k not in truncated)


def _strict_variants(surface: str) -> set[str]:
    """Normalized translit variants of ``surface`` with surname-ending forms REMOVED."""
    full = translit_variants(surface) | {surface}
    endings: set[str] = set()
    for v in full:
        endings |= _surname_ending_variants(v)
    return {normalize_name(v) for v in (full - endings)} - {""}


def _full_variants(surface: str) -> set[str]:
    """Strict variants PLUS surname-ending forms — used only to DETECT the ending-only case.

    ``translit_variants`` folds surname endings in for a Cyrillic surface but not for a
    Latin one (there it is a pure exonym lookup), so ``Zelenskiy``/``Zelensky`` — two
    Latin surfaces — would otherwise look simply unrelated rather than ending-only, and
    the "not equality" rule would have nothing to suppress.
    """
    base = {normalize_name(v) for v in (translit_variants(surface) | {surface})} - {""}
    endings: set[str] = set()
    for v in base:
        endings |= _surname_ending_variants(v)
    return base | endings


def _alias_keys(aliases: Iterable[str]) -> set[str]:
    """Normalized, cross-script-expanded alias keys above the triviality floor.

    Expanding aliases through the STRICT variant set widens where the Tier-3 floors fire,
    which is the conservative direction: a floor firing means ABSTAIN (route to a human),
    never a merge.
    """
    out: set[str] = set()
    for a in aliases:
        if not a or not a.strip():
            continue
        for key in _strict_variants(a):
            if len(key) >= MIN_ALIAS_LEN:
                out.add(key)
    return out


def _identifier_keys(identifiers: Mapping[str, Any] | None) -> set[str]:
    """``{scheme: [values]}`` -> ``{'scheme:value'}``. Tolerates scalars and NULLs."""
    out: set[str] = set()
    for scheme, values in (identifiers or {}).items():
        if not scheme:
            continue
        s = str(scheme).strip().casefold()
        if values is None:
            continue
        seq = values if isinstance(values, list | tuple | set) else [values]
        for v in seq:
            if v is None:
                continue
            key = str(v).strip().casefold()
            if key:
                out.add(f"{s}:{key}")
    return out


def _is_proper_token_prefix(prefix: str, full: str) -> bool:
    """``prefix`` is a PROPER prefix of ``full`` ending on a token boundary.

    Both arguments are already ``normalize_name``-folded, so tokens are single-space
    separated. The boundary requirement is load-bearing: ``KV-88`` is not a truncation of
    ``KV-880``, it is a different part number that happens to share characters, and a
    character-prefix rule would disarm real identifiers.
    """
    return bool(prefix) and full != prefix and full.startswith(prefix + " ")


def _truncated_identifier_keys(
    shared: Iterable[str], left: SideFacts, right: SideFacts
) -> tuple[str, ...]:
    """Shared identifier keys that are merely a STEM of one side's own name (OI-230).

    The defect this closes: identifier extraction truncated ``RSASSA-PKCS1-v1.5`` and
    ``RSASSA-PKCS1-V1_5-SIGN`` — two different crypto primitives — to the same
    ``part_no=RSASSA-PKCS1``, and Tier 1 read the collision as deterministic identity, a
    false merge inside the tier that is supposed to be the safe one (invariant 4).

    The signature of that failure is structural, not lexical: if the shared value is a
    proper prefix of a side's OWN canonical name, then that name carries designator the
    identifier does not, so the identifier cannot distinguish the entity from its
    version/variant siblings — and the part of the two names that differs is exactly the
    part the identifier dropped. EITHER side suffices; requiring both would still admit
    ``FOO`` vs ``FOO v2`` on a ``FOO`` part number, which is the same class of error one
    truncation short.

    Names are compared through the STRICT translit variant set (and identifier values
    through ``normalize_name``, which folds Cyrillic via GOST) so a Cyrillic stem cannot
    evade the rule against a romanized name.
    """
    names: set[str] = set()
    for side in (left, right):
        names |= _strict_variants(side.compared_name)
        key = normalize_name(side.compared_name)
        if key:
            names.add(key)
    out: set[str] = set()
    for shared_key in shared:
        _, _, raw = shared_key.partition(":")
        value = normalize_name(raw)
        if any(_is_proper_token_prefix(value, n) for n in names):
            out.add(shared_key)
    return tuple(sorted(out))


def pair_features(left: SideFacts, right: SideFacts) -> PairFeatures:
    """Compute the deterministic feature block for a candidate pair. No I/O, no model."""
    # Equal NAMES are equal letter for letter: a Cyrillic one by its GOST form alone. The looser forms (BGN, an exonym) find
    # a name and show in alias_intersection; read as equality they would call 'АЭС' and 'AES' one name.
    lname, rname = left.compared_name, right.compared_name
    ln, rn = normalize_name(lname), normalize_name(rname)
    direct = bool(ln) and ln == rn

    strict_hit = direct or bool(_strict_variants(lname) & _strict_variants(rname))
    full_hit = strict_hit or bool(_full_variants(lname) & _full_variants(rname))

    identifier_overlap = tuple(
        sorted(_identifier_keys(left.identifiers) & _identifier_keys(right.identifiers))
    )

    alias_intersection = tuple(sorted(_alias_keys(left.aliases) & _alias_keys(right.aliases)))
    sides = (("left", left), ("right", right))
    # A 0-claim side is only "descriptive" when NOTHING else corroborates it: name equality
    # or a shared alias is corroboration, an identifier alone is not (that is the whole
    # point of the guard).
    corroborated = strict_hit or bool(alias_intersection)

    return PairFeatures(
        name_equal=strict_hit,
        translit_variant_hit=strict_hit and not direct,
        surname_ending_only=full_hit and not strict_hit,
        alias_intersection=alias_intersection,
        identifier_overlap=identifier_overlap,
        identifier_overlap_truncated=_truncated_identifier_keys(identifier_overlap, left, right),
        same_class=left.entity_class == right.entity_class,
        # v1 ``merge_gate`` parity: an 'unknown' type on either side does not block.
        type_compatible=(
            left.entity_type == right.entity_type
            or "unknown" in (left.entity_type, right.entity_type)
        ),
        left_claims=left.claim_count,
        right_claims=right.claim_count,
        combined_claims=left.claim_count + right.claim_count,
        self_pair=str(left.entity_id) == str(right.entity_id),
        left_active=left.status == "active",
        right_active=right.status == "active",
        both_provisional=left.status != "active" and right.status != "active",
        left_live=left.status in LIVE_STATUSES,
        right_live=right.status in LIVE_STATUSES,
        fragment_name=tuple(s for s, side in sides if is_fragment_name(side.compared_name)),
        descriptive_side=(
            () if corroborated else tuple(s for s, side in sides if side.claim_count == 0)
        ),
        member_of_parent=_member_of_parent_any_form(left, right),
    )


def _side_forms(side: SideFacts) -> list[str]:
    """The side's canonical name + its aliases, de-duplicated in order, empties dropped."""
    out: list[str] = []
    for form in (*name_forms(side.canonical_name), *side.aliases):
        if form and form not in out:
            out.append(form)
    return out


def _member_of_parent_any_form(left: SideFacts, right: SideFacts) -> bool:
    """OI-654: the M10 input over EVERY form pair (canonical + aliases, both sides). PURE.

    The pre-fix reading compared the two CANONICAL names only, so a designator_split item whose
    member left because it is a parent ALIAS + one designator run (the repair's forward anchor,
    ``designator_split.leaving_direction``) escaped the guard whenever the parent's canonical was
    not that anchor (3 of 92 open items, eval/reports/session-131/r654/p01_m10_forms.out). The
    canonical pair is the first pair tried, so this reading is a SUPERSET of the old one: it can
    only add a refusal (invariant 4, split over merge), never remove one. Each pair is read on
    its own, so rule 5's exact-known-form exemption applies per pair, as on the canonical pair.
    """
    right_forms = _side_forms(right)
    return any(
        member_of_parent_reason(x, [y]) is not None for x in _side_forms(left) for y in right_forms
    )


# ---------------------------------------------------------------------------
# F2 payload disclosure (session-42 plan §1) — a PURE helper, wired only behind the
# ``containment_v1`` payload variant. Nothing in the production path calls it.
# ---------------------------------------------------------------------------
def _name_tokens(name: str | None) -> list[str]:
    return [t for t in normalize_name(name).split(" ") if t]


def _fold_plural(token: str) -> str:
    """Trailing-``s`` fold. English-shaped BY DESIGN (plan amendment A7).

    Deliberately not a stemmer: a stemmer would fold ``versions``/``version`` and
    ``analyses``/``analysis`` alike, and every extra fold widens a MERGE-ward signal on a
    plane tuned for false-merge ≈ 0. The short-token guard keeps ``as``/``is`` intact.
    """
    return token[:-1] if len(token) > 3 and token.endswith("s") else token


def _clip_tokens(tokens: Sequence[str]) -> list[str]:
    return [t[:DISCLOSED_TOKEN_MAX_LEN] for t in tokens[:MAX_DISCLOSED_TOKENS]]


def name_disclosure(left_name: str | None, right_name: str | None) -> dict[str, Any] | None:
    """The token-containment / plural relation between two canonical names, or ``None``.

    Measured (session-42 pack §c.3): 8 of 8 dev false rejects of the session-41 stack are
    the token-subset/containment or singular-plural shape. The information is computable
    but is NOT in the model payload — ``as_model_json`` discloses ``name_equal``, aliases
    and identifiers and nothing about containment. This is what the ``containment_v1``
    payload variant discloses; it is otherwise unused, and it never decides anything.

    The returned mapping (all fields computed over ``normalize_name`` token sequences):

    * ``token_subset`` — ``"left_in_right"`` / ``"right_in_left"``, PRESENT only when one
      side's token SET is a proper subset of the other's; absent otherwise;
    * ``extra_tokens`` — the containing side's surplus tokens, present only alongside
      ``token_subset``;
    * ``plural_only_diff`` — the two token SEQUENCES are equal after :func:`_fold_plural`
      but differ before it;
    * ``left_only`` / ``right_only`` — each side's tokens absent from the other, in name
      order, deduplicated.

    Both lists (and ``extra_tokens``) are capped at :data:`MAX_DISCLOSED_TOKENS` entries of
    :data:`DISCLOSED_TOKEN_MAX_LEN` characters (MF-6).

    **Returns ``None`` when there is NO signal at all** — no containment direction, no
    plural-only difference, and no shared token. That covers the two uninformative
    extremes: identical names (``name_equal`` already says so, and both diffs are empty)
    and wholly unrelated names (where the diffs would merely restate the two names the
    payload already carries). ``None`` means the variant omits the key entirely, so the
    disclosure can never degrade into a restatement of the evidence above it.

    Pure: no I/O, no model, no DB. Order-deterministic and symmetric under a swap of the
    two arguments (the direction and the two diff lists swap with them).
    """
    lt, rt = _name_tokens(left_name), _name_tokens(right_name)
    if not lt or not rt:
        return None
    ls, rs = set(lt), set(rt)
    left_only = [t for t in dict.fromkeys(lt) if t not in rs]
    right_only = [t for t in dict.fromkeys(rt) if t not in ls]
    shared = ls & rs

    token_subset: str | None = None
    extra: list[str] = []
    if ls < rs:
        token_subset, extra = "left_in_right", right_only
    elif rs < ls:
        token_subset, extra = "right_in_left", left_only

    folded = [_fold_plural(t) for t in lt] == [_fold_plural(t) for t in rt]
    plural_only_diff = folded and lt != rt

    if token_subset is None and not plural_only_diff and not shared:
        return None
    if token_subset is None and not plural_only_diff and not (left_only and right_only):
        # Shared tokens but nothing distinguishing on one side: the names are equal, and
        # ``name_equal`` is the field that says so.
        return None

    out: dict[str, Any] = {}
    if token_subset is not None:
        out["token_subset"] = token_subset
        out["extra_tokens"] = _clip_tokens(extra)
    out["plural_only_diff"] = plural_only_diff
    out["left_only"] = _clip_tokens(left_only)
    out["right_only"] = _clip_tokens(right_only)
    return out
