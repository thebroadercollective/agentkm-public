"""E6 Task 2 — the OI-144 scope probe SCORER: deterministic, pure, DB-free, model-free.

This module is the instrument the OI-144 verdict is read off. Everything in it is a pure
function of (pack, labels, raw rows, overlay) so a scorer change can be replayed over a
frozen ``raw.jsonl`` (``scope --rescore``) and two arms can be scored under provably the
same rules.

The five numbers (design §1.3 step 4) and the rules that make them mean something:

* **emission_recall** — an expected fact is HIT in a replicate when some claim's quote
  anchor-matches the label AND that claim's canonicalized scope carries one of the label's
  ``accepted_keys`` with a value matching ``scope_value``. Pooled recall counts labels hit in
  ``>= ceil(n_replicates/2)`` replicates: the defect being measured is *sporadic* emission,
  so a fact the model emits once in three passes is not "recalled".
* **emission_precision** — grounded / (grounded + fabricated + negative_violations) over the
  scope VALUES emitted on scope-bearing items. A claim whose quote anchor-matches an
  ``uncertain`` anchor leaves BOTH the numerator and the denominator (`[rM6]`, D-IMPL-226:
  disputes resolve by EXCLUSION, never by relabelling after seeing model output).
* **symmetry** — the direct anti-``0df7b620`` number: fraction of replicate PAIRS agreeing on
  the scope SET for a fact. ∅ counts as a set (`[B1]`) — ``{"algorithm": "SHA-512/256"}`` vs
  ``{}`` is exactly the tension class, so a pass that emitted nothing must be a disagreeing
  member of the pair, not a missing one. BOTH variants are reported: ``symmetry`` over labels
  ANCHOR-matched in ≥1 replicate, and ``symmetry_all_labels`` over ALL labels (a never-matched
  label contributes k(k-1)/2 AGREEING ∅ pairs). The design-literal one — "for each expected
  fact" (§1.3 step 4) — is ``symmetry_all_labels``, and that is the one ``bars.toml`` names
  `[N-3]`.
* **control_leakage** — control items with any scope emission in any replicate.
* **anchor_score / anchor_delta** — filled by the runner (Task 3), not here.

--------------------------------------------------------------------------------------
PRE-REGISTERED SCORING RULES (fold of the Fable review; paste-ready for ``PREREG-e6.md``)
--------------------------------------------------------------------------------------

**R1 — `ru-inflect`, the Cyrillic inflection fold.** Design §1.3 step 2 orders this scorer to
handle the D-IMPL-141 erratum class ("RU-verbatim scope VALUES vs EN label tokens,
value-language canonicalization"). The measured shape of that class in the incumbent dry-run
is *inflection*, not translation: the model lemmatises to the nominative
(``period: "третий квартал"``) where the chunk carries an oblique case
(``"в третьем квартале"``). The fold is deterministic and stated exhaustively:

    ru_stem(t): if `t` consists SOLELY of Cyrillic letters, strip the LONGEST suffix in the
    closed set RU_ENDINGS such that at least MIN_STEM (= 4) characters remain; otherwise
    return `t` unchanged. Tokens shorter than MIN_STEM + 1 are therefore never folded.

    Two tokens are INFLECTION-EQUIVALENT iff their stems are equal.
    Two values are INFLECTION-EQUAL iff they hold the same NUMBER of tokens and every
    token pair, in order, is inflection-equivalent.
    A text CONTAINS a value by inflection iff some window of `len(tokens(value))` consecutive
    text tokens is inflection-equal to the value's tokens.

RU_ENDINGS is a closed, committed list of Russian inflectional endings (≤3 chars). Because a
non-ending tail can never be stripped, ``город``/``горох`` (tails ``д``/``х``) do NOT fold
together, while ``третий``/``третьем``, ``квартал``/``квартале``, ``вторая``/``второй`` and
``очередь``/``очереди`` do. The fold applies IDENTICALLY in three places, so no number can
disagree with another: `value_matches` (rule ``inflection``), the grounding check
(`value_grounding` -> ``inflection``), and the symmetry scope-set key (`scope_key`).

**R2 — `number` (M2).** Fires iff the verbatim number tokens of the two values are non-empty
and EQUAL *and* every non-numeric LABEL token is matched (exact or ``ru-inflect``) by some
non-numeric claim token. ``"Spring 2023"`` vs ``"Autumn 2023"`` is therefore a MISS.

**R3 — `token-subset` (M3).** Fires iff every label token is matched (exact or ``ru-inflect``)
by a claim token, the claim carries at most ``len(label tokens) + 2`` tokens `[M5]`, AND no
EXTRA claim token (one no label token consumed) carries a digit, and the claim value does not
carry a ``/`` the label value lacks. This is what refuses ``"SHA-512/256"`` against a
``"SHA-512"`` label — the ``0df7b620`` class itself, which the un-guarded rule scored a hit.

**R4 — ambiguity is a MISS (M3).** A claim that HITS more than one label on the same item is
AMBIGUOUS: it contributes to no label's recall (it still contributes its scope to the symmetry
set, because it is a real emission). Counted as ``counters.ambiguous_claims``.

**R5 — the replicate scope SET is order-independent (M4/M5).** A label's scope set in a
replicate is the UNION over ALL claims whose quote anchor-matches that label of
``{(canonical key, scope_key(value))}``, where ``scope_key`` is the ``ru-inflect`` stem tuple
of the normalised value. ∅ when no claim anchor-matched. Nothing depends on claim order, and
``"2023 г."`` and ``"2023"`` are the SAME set member (byte parity is not a gate, OI-69).

**R6 — "matched" is what `symmetry` restricts to (M6).** ``symmetry`` pools the labels for
which some claim ANCHOR-matched in ≥1 replicate (``matched_by_label > 0``) — including labels
whose every match carried only unmappable keys and therefore an ∅ set. That is the docstring's
non-None pin `[rB1]`, mechanised.

**R7 — an uncertain anchor excludes, twice over (rM6 / n3).** A claim whose quote
anchor-matches an ``uncertain`` anchor leaves both sides of the precision fraction; and a
LABEL whose own anchor is contained in an ``uncertain`` anchor is dropped from the recall and
symmetry denominators entirely (``n.labels_excluded_by_uncertain_anchor``).

**R8 — a failed unit is a MISSING replicate, not an empty one (m2).** Error rows in
``raw.jsonl`` name their unit as ``r{replicate}/b{batch}``; the (replicate, batch) slots they
name are DROPPED from every denominator for the items of that batch, and the scored body
carries ``incomplete: true``. Counting a crashed unit as "the model emitted nothing" would
deflate recall and inflate symmetry.

Two rules that are easy to get wrong and are therefore mechanised here:

1. **The alias table is never mutated `[M4]`.** ``oi207_scope_census.alias_overlay``
   overlays ``SCOPE_KEY_ALIASES`` IN PLACE, which is right for a census that wants production
   semantics and wrong for a scorer that shares a process with anything else. `canonical_scope`
   works on a COPY, and an unmapped key is RETURNED as an unmappable miss rather than dropped
   the way `canonicalize_scope` drops it — a silently dropped key would read as "the model
   emitted nothing", which is the opposite of what happened.
2. **"Matched" is pinned `[rB1]`**: `claim_matches_label` returns non-None whenever the quote
   anchor-matches, even when the scope carries only unmappable keys. Such a claim contributes
   the EMPTY scope set — it participates in symmetry (it is a real emission that disagrees
   with a correct one) but is not a recall hit.
"""

# OI-487 EXACT-KEY (session 108): group_key, symmetry_pairs and values_agree compare LLM wording by normalised string identity
# (eval E11). The pinned windows' verdicts were read through them; before any NEW E6 window, re-derive
# symmetry / metric A through a semantic arm or mark them report-only (the WINDOWS guard test enforces it).
# Register: eval/OI487-EXACT-KEY-REGISTER.txt row(s) E11a-c. OI-487 EXACT-KEY end

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from km.claims.resolve import _normalize_surface
from km.claims.scope_vote import SCOPE_KEY_ALIASES, SCOPE_KEYS
from model_validator.common import LOAD_NOTE, TRUST_SCOPE, anchor_matches, norm_text

__all__ = [
    "CENSUS_EXCLUDED_FAMILIES",
    "CLAIM_FIELDS",
    "COLLISION_AGGREGATION",
    "LAYERSKIP_FAMILY",
    "LAYERSKIP_FAMILY_ITEMS",
    "MIN_STEM",
    "POLARITY_VALUES",
    "QUOTE_PATH",
    "RU_ENDINGS",
    "SCHEMA",
    "ItemScore",
    "Match",
    "canonical_scope",
    "claim_matches_label",
    "claim_quote",
    "group_disagrees",
    "group_key",
    "load_overlay",
    "norm_value",
    "ru_stem",
    "scope_key",
    "score_item",
    "score_pack",
    "symmetry_pairs",
    "value_grounding",
    "value_matches",
    "value_numbers",
    "values_agree",
]

#: Claim fields this scorer reads, PINNED against `load_extractor_output_schema()` AND
#: `dataclasses.fields(StagedClaim)` by `test_schema_fields_still_exist` — a rename on either
#: side of the staging boundary must break a test, not a number.
CLAIM_FIELDS = ("entity_surface", "attribute_surface", "value_raw", "polarity", "scope")

#: The FALLBACK for `[scope].directional_family_n` (design §1.5). The pinned value in
#: `bars.toml` is the authority; this is what a scorer run with no bars in hand uses, and the
#: two are checked equal by `test_the_directional_default_matches_the_shipped_bar`.
DIRECTIONAL_FAMILY_N = 10

#: The scored-body schema version. **1** is what window 1 was scored under; **2** adds the
#: round-1b census (metric A/B, leakage per replicate, the ∅/∅ share) as a strict SUPERSET —
#: every schema-1 key keeps its name, its shape and its value, so a w1 ``raw.jsonl`` re-scored
#: by this code renders unchanged and only the readers of the NEW keys are window-scoped
#: (plan `[Y4]`).
SCHEMA = 2

#: The pack family that carried 99 of the incumbent's 105 w1 unscoped collisions, pre-registered
#: BY NAME with its item count so "absolute <= N on the layerskip family" is read at the
#: resolution it actually has: ``k = 5`` items (``pack.jsonl`` ``sc-020``…``sc-024``, all ``en``),
#: NOT the ~10 of `[scope].directional_family_n` (plan §2.1 `[V8][W4]`). 1/5 resolution.
LAYERSKIP_FAMILY = "layerskip"
LAYERSKIP_FAMILY_ITEMS = 5

#: Families excluded from the metric-A census and from its per-100 DENOMINATOR: controls carry
#: no facts to collide and the anchor family is a W2 extraction reading, not a scope reading
#: (plan `[W5]`: the denominator is "scope-item claims").
CENSUS_EXCLUDED_FAMILIES = ("control", "w2-anchor")

#: The PINNED group aggregation for metric A (owner sitting D3, plan `[X9]`): a group of >= 3
#: values agrees iff ONE member covers every other. ``pairwise`` is computed and REPORTED
#: beside it, never gated — on w1 the two differ by exactly one candidate group (``sc-028``).
COLLISION_AGGREGATION = "covering"

#: The claim quote lives at ``span.quote`` in the extractor OUTPUT schema `[M7]`.
QUOTE_PATH = ("span", "quote")

POLARITY_VALUES = ("affirms", "negates")

_SCOPE_KEY_SET = frozenset(SCOPE_KEYS)

#: A number token: digits with an OPTIONAL single decimal separator, kept VERBATIM. `10,5`
#: and `10.5` are deliberately NOT unified — a RU decimal comma against an EN decimal point is
#: a real cross-language value mismatch, and unifying them would silently pass `10,5 млн т`
#: as `10.5 million t`.
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")
_DIGIT_RE = re.compile(r"\d")

#: Punctuation stripped from the ENDS of a value before comparison (`"2023 г."` -> `2023 г`).
_EDGE_PUNCT = " \t\r\n.,;:!?\"'«»()[]{}—–-"

#: R1: the shortest stem `ru_stem` will leave behind. Below this a token is compared
#: VERBATIM — `год`/`года` are NOT folded together, which is the conservative direction.
MIN_STEM = 4

#: R1: the CLOSED set of Russian inflectional endings the fold may strip, longest first. A
#: tail that is not in this list is not an ending, so the two tokens are different words.
RU_ENDINGS: tuple[str, ...] = tuple(
    sorted(
        {
            # 3-char
            "ами",
            "ями",
            "ого",
            "его",
            "ому",
            "ему",
            "ыми",
            "ими",
            "ьем",
            "ьей",
            "ьям",
            "ьях",
            "ьми",
            # 2-char
            "ая",
            "яя",
            "ое",
            "ее",
            "ой",
            "ей",
            "ый",
            "ий",
            "ым",
            "им",
            "ых",
            "их",
            "ом",
            "ем",
            "ов",
            "ев",
            "ам",
            "ям",
            "ах",
            "ях",
            "ые",
            "ие",
            "ии",
            "ию",
            "ия",
            "ье",
            "ья",
            "ьи",
            "ью",
            "ею",
            "ою",
            # 1-char
            "а",
            "е",
            "и",
            "й",
            "о",
            "у",
            "ы",
            "ь",
            "я",
            "ю",
        },
        key=lambda s: (-len(s), s),
    )
)

_CYRILLIC_RE = re.compile(r"^[Ѐ-ӿ]+$")


# ------------------------------------------------------------------------ the overlay


def load_overlay(path: Path | str) -> dict[str, str]:
    """Read ``aliases-overlay.json``; keys starting with ``_`` are prose, not aliases.

    A MISSING file is an empty overlay, not an error: the incumbent baseline runs before the
    overlay is populated, by construction (`[N-5]` — the overlay is derived FROM that run).

    m5: every VALUE must be a member of ``SCOPE_KEYS``. An overlay row pointing at a key
    production does not know would map an emitted key onto nothing, which reads downstream as
    "canonicalized fine" while silently scoring every value under it as a miss.
    """
    p = Path(path)
    if not p.exists():
        return {}
    body = json.loads(p.read_text(encoding="utf-8"))
    overlay = {str(k): str(v) for k, v in body.items() if not str(k).startswith("_")}
    bad = {k: v for k, v in overlay.items() if v not in _SCOPE_KEY_SET}
    if bad:
        raise SystemExit(
            f"{p}: {len(bad)} overlay row(s) map to a key that is not in SCOPE_KEYS: "
            f"{sorted(bad.items())}. An overlay may only RENAME an emitted key onto a "
            f"production scope key ({sorted(_SCOPE_KEY_SET)})."
        )
    return overlay


def _stringify(value: Any) -> str:
    """`scope_vote._stringify_scope_value`'s contract, reimplemented on the copy path."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def canonical_scope(
    scope: dict | None, overlay: dict[str, str], counters: dict
) -> tuple[dict, list[str]]:
    """`canonicalize_scope`'s logic run against a COPY of the alias table `[M4]`.

    Returns ``(canonical, unmappable_keys)``. The only behavioural difference from the shipped
    function is that an unmapped key is RETURNED as well as counted: production drops it
    because production has to store something, the scorer reports it because "the model emitted
    a key we have no mapping for" is a finding — it is what populates the overlay at the
    pre-execution review.
    """
    aliases = dict(SCOPE_KEY_ALIASES)  # a COPY; the shipped table is never touched
    aliases.update(overlay)
    out: dict[str, str] = {}
    unmappable: list[str] = []
    for raw_key in sorted(scope or {}, key=str):
        value = (scope or {})[raw_key]
        key = str(raw_key).strip().casefold()
        if key == "none":
            counters["scope_none_stripped"] = counters.get("scope_none_stripped", 0) + 1
            continue
        mapped = key if key in _SCOPE_KEY_SET else aliases.get(key)
        if mapped is None:
            unmappable.append(key)
            counters["scope_keys_dropped"] = counters.get("scope_keys_dropped", 0) + 1
            continue
        if value is None or mapped in out:
            counters["scope_keys_dropped"] = counters.get("scope_keys_dropped", 0) + 1
            continue
        out[mapped] = _stringify(value)
    return out, unmappable


# ------------------------------------------------------------------- value comparison


def norm_value(s: Any) -> str:
    """`norm_text` plus edge punctuation — the comparison form for a scope VALUE."""
    return norm_text(_stringify(s) if not isinstance(s, str) else s).strip(_EDGE_PUNCT)


def _tokens(s: str) -> list[str]:
    return [t for t in re.split(r"[\s/,;:()\[\]]+", norm_value(s)) if t]


def ru_stem(token: str) -> str:
    """R1: strip the longest RU_ENDINGS suffix leaving >= MIN_STEM chars, Cyrillic only.

    Non-Cyrillic tokens (Latin, digits, mixed) are returned unchanged: this fold is a claim
    about Russian morphology and nothing else. ``третьем`` -> ``трет``, ``квартале`` ->
    ``квартал``, ``горох`` -> ``горох`` (``х`` is not an ending).
    """
    if not _CYRILLIC_RE.match(token):
        return token
    for ending in RU_ENDINGS:
        if len(token) - len(ending) >= MIN_STEM and token.endswith(ending):
            return token[: -len(ending)]
    return token


def _stems(tokens: list[str]) -> list[str]:
    return [ru_stem(t) for t in tokens]


def scope_key(value: Any) -> str:
    """R5: the comparison key for a scope VALUE inside a symmetry set — normalised AND
    inflection-folded, so ``"2023 г."``/``"2023 г"`` and ``третий``/``третьем`` are one
    member, never two."""
    return " ".join(_stems(_tokens(norm_value(value))))


def _is_number(token: str) -> bool:
    return bool(_NUMBER_RE.fullmatch(token))


def value_matches(claim_value: Any, label_value: Any) -> tuple[bool, str]:
    """Does an emitted scope value mean the label's value? ``(ok, rule)``.

    Four rules, cheapest first, each named in the output so a reader can see WHICH
    equivalence carried a number:

    * ``exact`` — normalised equality.
    * ``inflection`` — R1: same token count, every token pair inflection-equivalent
      (``"вторая очередь"`` vs the label's ``"второй очереди"``).
    * ``number`` — R2: the verbatim number tokens agree and are non-empty AND every
      non-numeric label token is matched by a non-numeric claim token (``"2023 г."`` vs
      ``"2023"`` yes; ``"Spring 2023"`` vs ``"Autumn 2023"`` no). Separators are not unified,
      so ``10,5`` never equals ``10.5``.
    * ``token-subset`` — R3: every label token is matched by a claim token, the claim carries
      at most ``len(label tokens) + 2`` tokens `[M5]`, and no EXTRA claim token carries a
      digit or a ``/`` the label lacks (``"SHA-512/256"`` vs ``"SHA-512"`` is refused).
    """
    a, b = norm_value(claim_value), norm_value(label_value)
    if not a or not b:
        return False, ""
    if a == b:
        return True, "exact"
    ta, tb = _tokens(a), _tokens(b)
    sa, sb = _stems(ta), _stems(tb)
    if sa and sa == sb:
        return True, "inflection"
    # The token cap `[M5]` guards BOTH inexact rules, not just token-subset: without it a
    # whole-sentence value "matches" a one-token year label by carrying the same digits.
    if len(ta) > len(tb) + 2:
        return False, ""
    na, nb = _NUMBER_RE.findall(a), _NUMBER_RE.findall(b)
    if na and nb and na == nb:
        # R2: the numbers agreeing is not enough — the words around them must agree too.
        label_words = [s for s, t in zip(sb, tb, strict=True) if not _is_number(t)]
        claim_words = {s for s, t in zip(sa, ta, strict=True) if not _is_number(t)}
        if all(w in claim_words for w in label_words):
            return True, "number"
    if sb and set(sb) <= set(sa):
        # R3: what the label did NOT ask for is what turns a match into the 0df7b620 class.
        wanted = set(sb)
        extra = [t for t, s in zip(ta, sa, strict=True) if s not in wanted]
        if not any(_DIGIT_RE.search(t) for t in extra) and not ("/" in a and "/" not in b):
            return True, "token-subset"
    return False, ""


def value_grounding(value: Any, text: str) -> str:
    """Is the emitted value IN the item text? ``"verbatim"`` | ``"inflection"`` | ``""``.

    R1 applies here too: ``period: "третий квартал"`` against a chunk reading ``"в третьем
    квартале"`` is a LEMMATISED emission, not a fabricated one, and scoring it as fabrication
    is what drove the incumbent dry-run's precision to 0.065 on 27 such values.
    """
    v = norm_value(value)
    if not v:
        return ""
    t = norm_text(text)
    if v in t:
        return "verbatim"
    vs = _stems(_tokens(v))
    ts = _stems(_tokens(t))
    if vs and len(ts) >= len(vs):
        for i in range(len(ts) - len(vs) + 1):
            if ts[i : i + len(vs)] == vs:
                return "inflection"
    return ""


# ------------------------------------------ the PINNED metric-A value rule and group key
#
# Round 1b, plan §2.1 `[W4][X9][V8]`, owner sitting D3. These three functions ARE the size of
# metric A: on the w1 replay the value rule alone is worth the candidate's whole reading
# (23 unscoped collisions under a plain inequality, 0 under this rule) and it moves the
# candidate's group CEILING 98 -> 69, so it is pinned in code, pre-registered in PREREG-e6-1b
# with the ``value_norm``/``norm_value`` version, and exercised on the frozen w1 logs.


def value_numbers(value: Any) -> tuple[str, ...]:
    """The value's numeric-token MULTISET (sorted), taken after ``norm_value``.

    Verbatim tokens: ``10,5`` and ``10.5`` stay distinct (a RU decimal comma against an EN
    decimal point is a real cross-language mismatch, `_NUMBER_RE`'s pin). Units and words are
    NOT compared — that is the rule's deliberate shape, and `values_agree` below is where its
    one guard against over-merging lives.
    """
    return tuple(sorted(_NUMBER_RE.findall(norm_value(value))))


def _submultiset(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    counts = Counter(b)
    return all(counts[tok] >= n for tok, n in Counter(a).items())


def values_agree(a: Any, b: Any) -> bool:
    """PINNED `[W4]`: two values are ONE FACT iff, after normalisation, the numeric-token
    multiset of one is a SUBSET of the other's — **and both are non-empty**.

    ``"0.25 mL/25 ug"`` ⊇ ``"25 ug"`` and ``"августе 2002 года"`` ⊇ ``"2002"`` are one fact.

    The non-empty requirement is the plan's rule read at its only ambiguous point and is the
    CONSERVATIVE reading: a pair of number-free prose values has two empty multisets, and
    ``∅ ⊆ ∅`` would otherwise merge two genuinely different sentences into "one fact". The w1
    replay pins that this reading is the plan's: without it the incumbent's ``sc-075``
    ``rfc2104`` pair ("keys longer than L bytes are acceptable…" vs "less than L bytes is
    strongly discouraged") merges and the arm reads 102/113 instead of the pre-registered
    103/114. w1 cannot distinguish "both non-empty" from "at least one non-empty" (they score
    identically on both arms); "both" is chosen because it never merges on the ABSENCE of
    evidence.
    """
    na, nb = value_numbers(a), value_numbers(b)
    if norm_value(a) == norm_value(b):
        return True
    if not na or not nb:
        return False
    return _submultiset(na, nb) or _submultiset(nb, na)


def group_disagrees(values: Any, *, aggregation: str = COLLISION_AGGREGATION) -> bool:
    """Does a group of claim values hold >= 2 values that DISAGREE under the pinned rule?

    ``covering`` (PINNED, D3 `[X9]`): the group AGREES iff ONE member's numeric-token multiset
    covers every other member's. ``pairwise``: it agrees iff EVERY pair agrees. The two differ
    only on groups of >= 3 — on w1, on exactly one candidate group (``sc-028`` ``dosage``,
    where ``0.5 ml/5 ug … and 50 ug …`` covers both ``5 ug`` and ``50 ug`` while ``{5}`` and
    ``{50}`` disagree pairwise) — which is why the reading under BOTH is always reported.
    ``plain`` is the pre-1b value INEQUALITY (any two distinct normalised values disagree), the
    investigation's B5 rule, kept as the reference reading the pinned rule is measured against.
    """
    vs = sorted({norm_value(v) for v in values})
    if len(vs) < 2:
        return False
    if aggregation == "plain":
        return True
    nums = [value_numbers(v) for v in vs]
    if aggregation == "covering":
        # `vs` is deduplicated, so i == j is the only self-pair; every other member must be
        # covered by the candidate member under the SAME non-empty guard as `values_agree`.
        return not any(
            all(
                i == j or (nums[i] and nums[j] and _submultiset(nums[j], nums[i]))
                for j in range(len(vs))
            )
            for i in range(len(vs))
        )
    return any(
        not values_agree(vs[i], vs[j]) for i in range(len(vs)) for j in range(i + 1, len(vs))
    )


def group_key(claim: dict, *, normalise: bool = True) -> tuple[str, str]:
    """The census's (entity, attribute) identity `[V8]`.

    ``normalise`` folds BOTH surfaces through ``km.claims.resolve._normalize_surface`` (NFKC +
    casefold + non-word→space + collapse) — the pipeline's own honest-identity normaliser, and
    the closest COMMITTED, replayable approximation to the production entity plan (whose
    blocking key is `_surface_key` and whose identity is `_plan_entity`'s LLM/embedding plan —
    neither replayable offline). It is named as an approximation, never as the resolver.
    Raw surfaces would let wording variance ("Llama-2-7b-hf" / "Llama 2 7B") FRAGMENT groups
    and so REWARD a model for surface instability with no scope emitted at all;
    ``group_fragmentation_rate`` reports how big that mover actually was.
    """
    ent = str(claim.get("entity_surface") or "")
    att = str(claim.get("attribute_surface") or "")
    if not normalise:
        return (ent, att)
    return (_normalize_surface(ent), _normalize_surface(att))


def claim_quote(claim: dict) -> str:
    """The claim's grounding quote, from either shape.

    The extractor OUTPUT schema nests it at ``span.quote`` `[M7]`; the STAGED dict
    `common.extract_batch` returns is FLAT (``asdict(StagedClaim)``, extract.py:1826 /
    types.py:39). Both reach this scorer — raw model rows in a fixture, staged claims in a
    real ``raw.jsonl`` — so both are read here rather than being normalised at three call
    sites.
    """
    span = claim.get(QUOTE_PATH[0])
    if isinstance(span, dict) and span.get(QUOTE_PATH[1]):
        return str(span[QUOTE_PATH[1]])
    return str(claim.get("quote") or "")


# --------------------------------------------------------------------------- matching


@dataclass(frozen=True)
class Match:
    """One claim against one label. ``key`` is the accepted scope key that carried the match,
    or ``""`` when the claim anchor-matched but emitted no correct key (still a MATCH `[rB1]`,
    contributing whatever scope set it did emit — possibly ∅)."""

    key: str
    rule: str
    grounded: bool
    unmappable: list[str]
    scope: dict = field(default_factory=dict)

    @property
    def is_hit(self) -> bool:
        return bool(self.key)

    @property
    def scope_set(self) -> frozenset:
        """R5: ``(key, inflection-folded value)`` pairs — order- and byte-independent."""
        return frozenset((k, scope_key(v)) for k, v in self.scope.items())


def claim_matches_label(
    claim: dict, label: dict, item_text: str, overlay: dict[str, str], counters: dict
) -> Match | None:
    """``Match`` when the claim's quote anchor-matches the label, else None `[rB1]`."""
    quote = claim_quote(claim)
    if not anchor_matches(quote, label):
        return None
    canonical, unmappable = canonical_scope(claim.get("scope"), overlay, counters)
    want = norm_value(label.get("scope_value"))
    for key in label.get("accepted_keys") or []:
        if key not in canonical:
            continue
        ok, rule = value_matches(canonical[key], want)
        if ok:
            grounded = bool(value_grounding(canonical[key], item_text))
            return Match(
                key=key, rule=rule, grounded=grounded, unmappable=unmappable, scope=canonical
            )
    return Match(key="", rule="", grounded=False, unmappable=unmappable, scope=canonical)


def symmetry_pairs(scope_sets: list[frozenset]) -> tuple[int, int]:
    """``(agreeing pairs, total pairs)`` over the PRESENT replicates — ∅ is a set `[B1]`."""
    agree = 0
    total = 0
    for i in range(len(scope_sets)):
        for j in range(i + 1, len(scope_sets)):
            total += 1
            if scope_sets[i] == scope_sets[j]:
                agree += 1
    return agree, total


# ------------------------------------------------------------------------ item scoring


@dataclass
class ItemScore:
    item_id: str
    family: str
    language: str
    expected: int
    hit_by_label: list[int]  # per label: in how many replicates it was hit
    matched_by_label: list[int]  # per label: in how many replicates a claim ANCHOR-matched
    scope_sets_by_label: list[list[frozenset]]  # per label, per replicate (∅ when unmatched)
    #: Round 1b: per label, per PRESENT replicate, did any claim anchor-match? The counts above
    #: cannot answer "which replicates", and both `presence_stability` (metric B) and
    #: `symmetry_conditional` are defined on the both-anchored subset.
    anchored_by_label: list[list[bool]]
    fabricated_values: int  # R1: values in NEITHER form -> the real fabrications
    inflection_values: int  # grounded only under `ru-inflect`
    grounded_values: int  # verbatim in the item text
    unmappable_misses: int
    negative_violations: int
    excluded_uncertain: int  # uncertain ANCHORS declared on this item
    excluded_labels: int  # R7/n3: labels dropped because an uncertain anchor contains them
    ambiguous_claims: int  # R4: claims that hit more than one label
    hits_ungrounded: int  # hits whose matched value is in neither form (m9)
    replicates_scored: int  # R8: replicates that actually ran for this item
    leaked: bool  # a control item that emitted any scope
    #: Round 1b B4 bucket: (label, replicate) slots where a claim ANCHOR-matched and NO
    #: anchored claim emitted any scope, split by where the label's discriminator ended up.
    b_slots: int
    b_slots_entity: int
    b_slots_attribute: int
    #: The investigation's order-dependent (first anchored claim) count, reference only.
    b_slots_entity_first: int
    match_rules: Counter = field(default_factory=Counter)
    unmappable_keys: Counter = field(default_factory=Counter)
    #: `canonical_scope`'s audit counters for this item's PRECISION pass (the recall pass
    #: canonicalizes the same claims again, so counting both would double every drop).
    counters: dict = field(default_factory=dict)


def _emits_scope(claim: dict) -> bool:
    """Did the model put ANYTHING in ``scope``? Pre-canonicalization on purpose: an
    off-vocabulary key on a control chunk is over-emission just as much as an in-vocabulary
    one, and the control leakage watch is about the model's behaviour, not ours."""
    scope = claim.get("scope")
    if not isinstance(scope, dict):
        return False
    return any(k for k in scope if str(k).strip().casefold() != "none")


def _active_labels(labels: list[dict], uncertain: list[dict]) -> tuple[list[dict], int]:
    """R7/n3: drop labels whose own anchor is CONTAINED in an ``uncertain`` anchor.

    Such a label cannot be scored without adjudicating the dispute the two label passes
    could not settle, and D-IMPL-226 resolves a dispute by EXCLUSION.
    """
    if not uncertain:
        return list(labels), 0
    anchors = [norm_text(str(u.get("quote_anchor") or "")) for u in uncertain]
    anchors = [u for u in anchors if u]
    kept: list[dict] = []
    dropped = 0
    for label in labels:
        anchor = norm_text(str(label.get("quote_anchor") or ""))
        if anchor and any(anchor in u for u in anchors):
            dropped += 1
            continue
        kept.append(label)
    return kept, dropped


def _discriminator_slot(claims: list[dict], want: Any) -> str:
    """B4 (round 1b): did the label's discriminator land in ``entity_surface`` /
    ``attribute_surface`` instead of ``scope``? Returns the field name, or ``""``.

    ANY anchored claim counts, entity first — order-INDEPENDENT on purpose. The investigation
    script (`investigations/scope_deep.py:elsewhere`) read only ``anchored[0]``, so its number
    depends on the model's output order and UNDER-counts whenever a later anchored claim on the
    same slot carries the discriminator: on the w1 replay that is 160/241 vs 173/241
    (incumbent) and 100/120 vs 109/120 (candidate). Both are reported —
    ``in_entity_surface_first_claim`` reproduces the plan's quoted figure — and the
    order-independent one is the reading, because a scorer number that moves with claim order
    is not a model property (R4/R5).
    """
    for field_name in ("entity_surface", "attribute_surface"):
        for claim in claims:
            if _surface_carries(claim, field_name, want):
                return field_name
    return ""


def _surface_carries(claim: dict, field_name: str, want: Any) -> bool:
    surface = str(claim.get(field_name) or "")
    if not surface:
        return False
    wanted = norm_value(want)
    return value_matches(surface, want)[0] or bool(wanted and wanted in norm_text(surface))


def _discriminator_slot_first(claims: list[dict], want: Any) -> str:
    """The investigation's order-DEPENDENT form, kept only to reproduce its published number."""
    if not claims:
        return ""
    for field_name in ("entity_surface", "attribute_surface"):
        if _surface_carries(claims[0], field_name, want):
            return field_name
    return ""


def score_item(
    item: dict,
    label_row: dict,
    replicate_claims: list[list[dict]],
    overlay: dict[str, str],
) -> ItemScore:
    """Score ONE pack item over its PRESENT replicate claim lists. Pure, order-deterministic.

    ``replicate_claims`` carries one entry per replicate that RAN (R8): a failed unit is
    absent, never an empty list.
    """
    counters: dict = {}  # recall pass (discarded: the precision pass audits the same claims)
    audit: dict = {}  # precision pass — the reported canonicalization counters
    all_labels = list(label_row.get("labels") or [])
    negatives = list(label_row.get("negative_advisory") or [])
    uncertain = list(label_row.get("uncertain") or [])
    labels, dropped_labels = _active_labels(all_labels, uncertain)
    text = str(item.get("text") or "")
    is_control = item.get("family") == "control"

    hit_by_label = [0] * len(labels)
    matched_by_label = [0] * len(labels)
    scope_sets: list[list[frozenset]] = [[] for _ in labels]
    anchored_flags: list[list[bool]] = [[] for _ in labels]
    b_slots = b_entity = b_attribute = b_entity_first = 0
    fabricated = grounded = inflection = 0
    unmappable_misses = negative_violations = ambiguous = ungrounded = 0
    leaked = False
    rules: Counter = Counter()
    unmappable_keys: Counter = Counter()

    for claims in replicate_claims:
        # One matrix per replicate: claim index -> label index -> Match. Everything below
        # reads it, so no number can depend on the order claims arrive in (R4/R5).
        matrix: list[dict[int, Match]] = []
        for claim in claims:
            row: dict[int, Match] = {}
            for idx, label in enumerate(labels):
                match = claim_matches_label(claim, label, text, overlay, counters)
                if match is not None:
                    row[idx] = match
            matrix.append(row)

        # R4: a claim that hits MORE THAN ONE label is ambiguous — it scores no recall.
        hitting = [{i for i, m in row.items() if m.is_hit} for row in matrix]
        ambiguous_idx = {c for c, hits in enumerate(hitting) if len(hits) > 1}
        ambiguous += len(ambiguous_idx)

        for idx in range(len(labels)):
            matches = [row[idx] for row in matrix if idx in row]
            if not matches:
                scope_sets[idx].append(frozenset())
                anchored_flags[idx].append(False)
                continue
            matched_by_label[idx] += 1
            anchored_flags[idx].append(True)
            # B4 bucket (round 1b): the label was anchored but NOTHING was put in `scope`.
            anchored_claims = [claims[c] for c, row in enumerate(matrix) if idx in row]
            if not any(cl.get("scope") for cl in anchored_claims):
                b_slots += 1
                want = labels[idx].get("scope_value")
                where = _discriminator_slot(anchored_claims, want)
                b_entity += int(where == "entity_surface")
                b_attribute += int(where == "attribute_surface")
                b_entity_first += int(
                    _discriminator_slot_first(anchored_claims, want) == "entity_surface"
                )
            # R5: the UNION over every anchor-matching claim, not the first one.
            union: frozenset = frozenset().union(*(m.scope_set for m in matches))
            scope_sets[idx].append(union)
            hits = [
                row[idx]
                for c, row in enumerate(matrix)
                if idx in row and row[idx].is_hit and c not in ambiguous_idx
            ]
            if hits:
                hit_by_label[idx] += 1
                rules[hits[0].rule] += 1
                if not hits[0].grounded:
                    ungrounded += 1

        for claim_idx, claim in enumerate(claims):
            if is_control and _emits_scope(claim):
                leaked = True
            quote = claim_quote(claim)
            # [rM6] a claim on a disputed anchor leaves BOTH sides of the precision fraction.
            if any(anchor_matches(quote, u) for u in uncertain):
                continue
            canonical, unmappable = canonical_scope(claim.get("scope"), overlay, audit)
            unmappable_misses += len(unmappable)
            unmappable_keys.update(unmappable)
            if is_control:
                continue
            # A claim that HIT a positive label on this item emitted exactly what the label
            # asked for, so it is never also a negative violation — even when a negative
            # anchor nests inside the positive one. That nesting is REAL in the frozen pack
            # (sc-030: the negative "single dose regardless of" is a substring of the label
            # "administered to this age group as a single dose regardless of"), and the
            # D-IMPL-191 demonstration is what surfaced it: without this clause, perfect
            # model output scores 3 fabricated negative violations. Pack-frozen, scorer-fixed.
            hit_positive = bool(hitting[claim_idx])
            violates = (
                bool(canonical)
                and not hit_positive
                and any(anchor_matches(quote, n) for n in negatives)
            )
            if violates:
                negative_violations += 1
                continue
            for value in canonical.values():
                kind = value_grounding(value, text)
                if kind == "verbatim":
                    grounded += 1
                elif kind == "inflection":
                    inflection += 1
                else:
                    fabricated += 1

    return ItemScore(
        item_id=str(item.get("item_id")),
        family=str(item.get("family") or ""),
        language=str(item.get("language") or ""),
        expected=len(labels),
        hit_by_label=hit_by_label,
        matched_by_label=matched_by_label,
        scope_sets_by_label=scope_sets,
        anchored_by_label=anchored_flags,
        fabricated_values=fabricated,
        inflection_values=inflection,
        grounded_values=grounded,
        unmappable_misses=unmappable_misses,
        negative_violations=negative_violations,
        excluded_uncertain=len(uncertain),
        excluded_labels=dropped_labels,
        ambiguous_claims=ambiguous,
        hits_ungrounded=ungrounded,
        replicates_scored=len(replicate_claims),
        leaked=leaked,
        b_slots=b_slots,
        b_slots_entity=b_entity,
        b_slots_attribute=b_attribute,
        b_slots_entity_first=b_entity_first,
        match_rules=rules,
        unmappable_keys=unmappable_keys,
        counters=audit,
    )


# ------------------------------------------------------------------------ pack scoring


_UNIT_RE = re.compile(r"^r(\d+)/(b\S+)$")


def _failed_slots(raw_rows: list[dict]) -> tuple[set[tuple[int, str]], int, int]:
    """R8/m2: the UNRESOLVED ``{(replicate, batch_id)}`` slots, plus two counts.

    Returns ``(unresolved slots, error rows, unresolved rows)``.

    An error row is ``{unit_id, error}`` (``self_load``'s guard) and carries no ``item_ids``;
    the unit id is the runner's ``r{replicate}/b{batch}``, which is how the failed slot is
    joined back to the batch's items. A RESUMED run retries an errored unit and appends a
    success row carrying the SAME unit id, so a slot that later succeeded is NOT a hole — only
    an error with no successful counterpart drops a replicate. An error row whose unit id does
    not parse cannot be joined to a batch: it cannot be dropped, so it is counted as
    unresolved and makes the run ``incomplete`` rather than silently vanishing.
    """
    errored: set[tuple[int, str]] = set()
    succeeded: set[tuple[int, str]] = set()
    n_errors = 0
    unparsed = 0
    for row in raw_rows:
        if row.get("error"):
            n_errors += 1
            m = _UNIT_RE.match(str(row.get("unit_id") or ""))
            if m:
                errored.add((int(m.group(1)), m.group(2)))
            else:
                unparsed += 1
            continue
        if (row.get("kind") or "extract") == "extract" and row.get("batch_id"):
            succeeded.add((int(row.get("replicate", 0)), str(row["batch_id"])))
    unresolved = errored - succeeded
    return unresolved, n_errors, len(unresolved) + unparsed


def _batch_index(batch_id: str) -> int | None:
    """``"b07" -> 7``; ``None`` when the id is not the runner's ``b%02d`` shape.

    The probe names batches by INDEX, and under ``--rotate`` the index is the only join back
    to the replicate's own plan row (fold round 1, `R8-under-rotate`).
    """
    text = str(batch_id)
    if not (text.startswith("b") and text[1:].isdigit()):
        return None
    return int(text[1:])


def _claims_by_item_slots(
    raw_rows: list[dict], k: int
) -> tuple[dict[str, dict[int, list[dict]]], int]:
    """`_claims_by_item` keyed by the TRUE replicate index, plus the dropped-slot count.

    Round 1b needs the index itself: metric A and the control-leakage rule are reported PER
    REPLICATE (plan §2.1, D9), and a list of present replicates cannot say which one a count
    belongs to when an earlier slot was dropped by R8.

    Resolving a FAILED (replicate, ``bNN``) to its items goes through the ``plan`` row's
    ``batch_plans`` list when the run recorded one. Under ``--rotate`` ``bNN`` names a
    DIFFERENT composition in every replicate, so the pre-1b fallback — the union of every
    replicate's rows carrying that id — strips the failed replicate from up to k times the
    right items and under-counts ``replicate_slots_dropped`` (fold round 1, `R8-under-rotate`).
    The union is kept ONLY for legacy logs with no ``batch_plans`` key (every window-1 run,
    which was fixed-composition, so there the two joins are identical) `[Y4]`.
    """
    batch_items: dict[str, set[str]] = defaultdict(set)
    for row in raw_rows:
        if row.get("kind") == "extract" and row.get("batch_id"):
            batch_items[str(row["batch_id"])].update(str(i) for i in (row.get("item_ids") or []))
    plan_row = next((r for r in raw_rows if r.get("kind") == "plan"), {})
    batch_plans = plan_row.get("batch_plans") or []

    def _items_for(replicate: int, batch_id: str) -> set[str]:
        index = _batch_index(batch_id)
        if batch_plans and index is not None and 0 <= replicate < len(batch_plans):
            plan = batch_plans[replicate]
            if 0 <= index < len(plan):
                return {str(i) for i in plan[index]}
        return batch_items.get(batch_id, set())

    failed, _n_errors, _n_unresolved = _failed_slots(raw_rows)
    missing: dict[str, set[int]] = defaultdict(set)
    dropped = 0
    for replicate, batch_id in failed:
        for item_id in _items_for(replicate, batch_id):
            missing[item_id].add(replicate)
            dropped += 1

    slots: dict[str, dict[int, list[dict]]] = defaultdict(dict)
    for row in raw_rows:
        # Only `extract` rows carry model output. `header` is metadata, `plan` is the runner's
        # M8 resume record, and an error row is the record that a unit did NOT run (R8).
        if row.get("error") or (row.get("kind") or "extract") != "extract":
            continue
        replicate = int(row.get("replicate", 0))
        if not 0 <= replicate < k:
            continue
        for item_id in row.get("item_ids") or []:
            slots[str(item_id)].setdefault(replicate, [])
        for claim in row.get("claims") or []:
            item_id = str(claim.get("_item_id") or "")
            if item_id:
                slots[item_id].setdefault(replicate, []).append(claim)

    by_item: dict[str, dict[int, list[dict]]] = {}
    for item_id, per_replicate in slots.items():
        present = sorted(r for r in per_replicate if r not in missing.get(item_id, set()))
        by_item[item_id] = {r: per_replicate[r] for r in present}
    return by_item, dropped


def _claims_by_item(raw_rows: list[dict], k: int) -> tuple[dict[str, list[list[dict]]], int]:
    """``item_id -> [claims per PRESENT replicate]`` plus the number of dropped slots.

    Header rows (``kind == "header"``, row 0 `[G3]`) are metadata. Error rows name a
    (replicate, batch) whose items lose THAT replicate from every denominator (R8) — counting
    a crashed unit as "the model emitted nothing" would deflate recall and inflate symmetry.
    """
    slots, dropped = _claims_by_item_slots(raw_rows, k)
    return {iid: [per[r] for r in sorted(per)] for iid, per in slots.items()}, dropped


def _ratio(num: int, den: int) -> float | None:
    return (num / den) if den else None


def _per100(num: int, den: int) -> float | None:
    r = _ratio(num, den)
    return None if r is None else r * 100.0


# ------------------------------------------------- metric A: the distinct-fact collision census

METRIC_A_DENOMINATOR = (
    "scope-item claims — claims emitted on non-control, non-anchor pack items, pooled over "
    "the k replicates (plan [W5]); on the w1 replay 1,938 (incumbent) / 1,771 (candidate)"
)


def _collision_counts(claims: list[dict], *, aggregation: str, normalise: bool) -> tuple[int, int]:
    """``(distinct-fact groups, of which UNSCOPED)`` for ONE item in ONE replicate."""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for claim in claims:
        groups[group_key(claim, normalise=normalise)].append(claim)
    n_groups = n_unscoped = 0
    for members in groups.values():
        values = [c.get("value_raw") for c in members]
        if not group_disagrees(values, aggregation=aggregation):
            continue
        n_groups += 1
        if not any(_emits_scope(c) for c in members):
            n_unscoped += 1
    return n_groups, n_unscoped


def collision_census(
    pack: list[dict],
    slots: dict[str, dict[int, list[dict]]],
    *,
    aggregation: str = COLLISION_AGGREGATION,
) -> dict:
    """Metric A `distinct_fact_unscoped_collisions` — per replicate AND pooled, ABSOLUTE and
    per 100 scope-item claims (plan §2.1 `[B2][B3][M4][W4][W5][X2][X9]`).

    A *distinct-fact group* is the claims on ONE scope item, in ONE replicate, sharing a
    normalised (entity, attribute) identity and holding >= 2 values that DISAGREE under the
    pinned subset rule; it is an *unscoped collision* when NO member carries scope — the
    production shape that mints a false tension.

    Construct validity (owner rule, session 70):

    (a) **Model property it moves on:** whether the model emits the discriminating scope on a
        multi-condition fact (the OI-144 defect itself). On the w1 replay it separates the arms
        99 -> 0 on the layerskip family under every group key tried.
    (b) **What else moves it:** claim VOLUME (fewer claims -> fewer groups; the per-100 form is
        reported for that reason and still does not neutralise it, because a group needs >= 2
        disagreeing values and so grows super-linearly in claims per item — hence metric A is
        never read without the realcorpus floor recall and metric B); the entity-surface habit
        (a model writing the discriminator INTO the entity has no collision and no scope — this
        census passes it, and `discriminator_in_entity_rate` reports how often that happens:
        173/241 = 0.718 incumbent, 109/120 = 0.908 candidate on w1); surface variance (folded into the group key, and
        `group_fragmentation_rate` measures the residual — ~2 % under a plain value rule and
        0 % under the pinned one on w1); the VALUE RULE itself (worth the candidate's entire
        w1 reading, 23 -> 0, and 29 of its 98 groups — which is why it is pinned in code and
        the plain-rule and pairwise readings are always reported beside the pinned one).
    (c) **Ceiling/floor:** NOT 1.0. The scope-stripped ceiling is every distinct-fact group,
        which is pack- and volume-dependent: on the w1 replay 114 / 69 groups = 5.88 / 3.90 per
        100 scope-item claims. The floor is 0, reachable by scoping everything (see the leakage
        report) AND by the entity-discriminator habit. Both are re-computed per arm here as
        ``distinct_fact_groups_*`` rather than assumed.
    """
    family_by_item = {str(i.get("item_id")): str(i.get("family") or "") for i in pack}
    n_layerskip_items = sum(1 for f in family_by_item.values() if f == LAYERSKIP_FAMILY)
    replicates = sorted({r for per in slots.values() for r in per})

    per_rep: dict[int, Counter] = {r: Counter() for r in replicates}
    fam: dict[str, Counter] = defaultdict(Counter)
    totals: Counter = Counter()

    for item_id, per in slots.items():
        family = family_by_item.get(item_id, "")
        if family in CENSUS_EXCLUDED_FAMILIES:
            continue
        for replicate, claims in per.items():
            groups, unscoped = _collision_counts(claims, aggregation=aggregation, normalise=True)
            raw_groups, _raw_unscoped = _collision_counts(
                claims, aggregation=aggregation, normalise=False
            )
            plain_groups, plain_unscoped = _collision_counts(
                claims, aggregation="plain", normalise=True
            )
            plain_raw_groups, _plain_raw_unscoped = _collision_counts(
                claims, aggregation="plain", normalise=False
            )
            pair_groups, pair_unscoped = _collision_counts(
                claims, aggregation="pairwise", normalise=True
            )
            row = {
                "claims": len(claims),
                "groups": groups,
                "unscoped": unscoped,
                "groups_raw_key": raw_groups,
                "plain_groups": plain_groups,
                "plain_groups_raw_key": plain_raw_groups,
                "plain_unscoped": plain_unscoped,
                "pairwise_groups": pair_groups,
                "pairwise_unscoped": pair_unscoped,
            }
            per_rep.setdefault(replicate, Counter()).update(row)
            fam[family].update(row)
            totals.update(row)

    den = totals["claims"]
    return {
        "unscoped_collisions_abs": totals["unscoped"],
        "unscoped_collisions_per100": _per100(totals["unscoped"], den),
        "distinct_fact_groups_abs": totals["groups"],
        "distinct_fact_groups_per100": _per100(totals["groups"], den),
        "scope_item_claims": den,
        "per100_denominator": METRIC_A_DENOMINATOR,
        "aggregation": aggregation,
        "per_replicate": [
            {
                "replicate": r,
                "unscoped_collisions_abs": per_rep[r]["unscoped"],
                "unscoped_collisions_per100": _per100(per_rep[r]["unscoped"], per_rep[r]["claims"]),
                "distinct_fact_groups_abs": per_rep[r]["groups"],
                "distinct_fact_groups_per100": _per100(per_rep[r]["groups"], per_rep[r]["claims"]),
                "scope_item_claims": per_rep[r]["claims"],
            }
            for r in sorted(per_rep)
        ],
        # `LAYERSKIP_FAMILY` is emitted even when it produced no claims: the bars lane's
        # contract key is `metric_a.family.layerskip.unscoped_collisions_abs`, and building
        # this dict only from families WITH claims made that key vanish exactly at the
        # family's best reading, 0 (fold round 1, `layerskip-key-absent`).
        "family": {
            name: {
                "unscoped_collisions_abs": c["unscoped"],
                "unscoped_collisions_per100": _per100(c["unscoped"], c["claims"]),
                "distinct_fact_groups_abs": c["groups"],
                "distinct_fact_groups_per100": _per100(c["groups"], c["claims"]),
                "scope_item_claims": c["claims"],
                # COUNTED from `pack`, never the constant: a `--limit` dry run or a pack edit
                # would otherwise emit a `pack_items` the census only ASSERTS, at exactly the
                # resolution the bars lane reads the layerskip absolute at (fold round 2,
                # `layerskip-pack-items-hardcoded`). `LAYERSKIP_FAMILY_ITEMS` stays as the
                # PRE-REGISTERED expectation, pinned against the shipped pack by a test.
                **({"pack_items": n_layerskip_items} if name == LAYERSKIP_FAMILY else {}),
            }
            for name, c in sorted({LAYERSKIP_FAMILY: Counter(), **fam}.items())
        },
        # The mover the group key exists to prevent, MEASURED rather than asserted `[V8][Y2]`.
        # The ratio is raw-surface groups / normalised-key groups and is TWO-SIDED about 1.0:
        # BELOW 1.0 means raw wording SPLIT disagreeing groups into singletons that no longer
        # count (fragmentation into singletons — the case that hides a collision); ABOVE 1.0
        # means raw wording split a group into fragments that EACH still disagree
        # (equivalently: normalisation merged already-disagreeing raw groups); exactly 1.0
        # means the two keys agree. Either departure from 1.0 is surface drift; the distance,
        # not the sign, is the signal. Fold round 2 (`construct-validity-fragmentation-rate`)
        # corrected an earlier comment here that claimed a floor at 1.0 and read fragmentation
        # upward.
        # Construct validity (owner rule, session 70):
        # (a) Model property: entity/attribute-SURFACE instability across the claims a model
        #     writes about one fact — the wording drift that would split a true collision into
        #     two innocent-looking groups.
        # (b) What else moves it: `_normalize_surface`'s aggressiveness (NFKC + casefold +
        #     non-word -> space) — a blunter fold hides more drift; the VALUE rule, since a
        #     group is only counted when it disagrees; and claim volume, since a group needs
        #     >= 2 values. MEASURED on the w1 replay: under the PINNED subset rule raw equals
        #     normalised exactly on both arms — incumbent 114/114, candidate 69/69, i.e. the
        #     emitted rate is 1.0 and the mover is 0 %; under the plain value rule the
        #     incumbent reads raw 114 / normalised 116 = 0.983, a ~2 % mover in the FRAGMENTING
        #     direction (the candidate reads 98/98 = 1.0 there too).
        # (c) Ceiling/floor: NO floor at 1.0 and no ceiling — it is a ratio of two counts and
        #     runs both ways (w1 plain 0.983; the unit fixture, where one entity written two
        #     ways fragments a group into singletons, 0.5). It is a DIAGNOSTIC on metric A's
        #     group key, never a rating term.
        "group_fragmentation_rate": _ratio(totals["groups_raw_key"], totals["groups"]),
        "group_fragmentation_terms": {
            "distinct_fact_groups_raw_surface": totals["groups_raw_key"],
            "distinct_fact_groups_normalised_key": totals["groups"],
            # The plain-rule pair the movers text quotes, EMITTED so the quoted w1 reading is
            # computed from the frozen logs by a test rather than typed into a docstring.
            "plain_rule_groups_raw_surface": totals["plain_groups_raw_key"],
            "plain_rule_groups_normalised_key": totals["plain_groups"],
            "movers": (
                "(a) entity/attribute-surface instability across the claims on one fact. "
                "(b) `_normalize_surface`'s aggressiveness, the value rule and claim volume; "
                "MEASURED on w1 the pinned subset rule reads raw = normalised exactly "
                "(incumbent 114/114, candidate 69/69 — a 0 % mover) and the plain value rule "
                "reads the incumbent raw 114 / normalised 116 = 0.983, a ~2 % mover. "
                "(c) Two-sided about 1.0 with NO floor at 1.0 and no ceiling: below 1.0 when "
                "raw wording splits a disagreeing group into singletons (w1 plain 0.983; unit "
                "fixture 0.5), above 1.0 when normalisation merges raw groups that each "
                "already disagreed; a DIAGNOSTIC on metric A's key, never gated."
            ),
        },
        # Never gated; reported so the sitting sees what the pinned rule is worth `[X2][X9]`.
        "reference_readings": {
            "plain_value_inequality": {
                "unscoped_collisions_abs": totals["plain_unscoped"],
                "distinct_fact_groups_abs": totals["plain_groups"],
            },
            "pairwise_aggregation": {
                "unscoped_collisions_abs": totals["pairwise_unscoped"],
                "distinct_fact_groups_abs": totals["pairwise_groups"],
            },
        },
        "definition": (
            "per replicate, groups of claims on a scope item sharing a normalised "
            "(entity, attribute) identity (km.claims.resolve._normalize_surface, an "
            "APPROXIMATION of the production entity plan) with >= 2 values that DISAGREE "
            "under the pinned numeric-token SUBSET rule with the covering aggregation "
            "(D3), where NO member carries scope. Per-100 denominator: " + METRIC_A_DENOMINATOR
        ),
    }


def leakage_per_replicate(pack: list[dict], slots: dict[str, dict[int, list[dict]]]) -> dict:
    """Control leakage, REPORT-ONLY, per replicate with the item ids (owner sitting D9, `[V3]`).

    (a) **Model property:** over-emission of scope on a chunk that has no scoped fact.
    (b) **Other movers:** n = 20 controls, so ONE item is 0.05 — the resolution is coarser than
        any difference worth a verdict; and the pooled ANY-replicate OR-rule rises mechanically
        with ``--rotate`` (a fresh batch context per replicate is more chances to leak), which
        is exactly the protocol change round 1b is making. Both are why it is not a rating term.
    (c) **Ceiling/floor:** 1.0 (scope on every control) / 0.0. It trades against metric A: an
        arm can drive metric A to its floor by scoping everything, and this is the counter-read.
    """
    controls = [str(i.get("item_id")) for i in pack if str(i.get("family") or "") == "control"]
    control_set = set(controls)
    replicates = sorted({r for per in slots.values() for r in per})
    rows = []
    for replicate in replicates:
        present = [c for c in controls if replicate in slots.get(c, {})]
        leaked = sorted(
            item_id
            for item_id in present
            if any(_emits_scope(c) for c in slots[item_id][replicate])
        )
        rows.append(
            {
                "replicate": replicate,
                "items_leaked": leaked,
                "n_leaked": len(leaked),
                "controls_present": len(present),
                "rate": _ratio(len(leaked), len(present)),
            }
        )
    return {
        "per_replicate": rows,
        "n_controls": len(control_set),
        "report_only": True,
        "note": (
            "REPORT-ONLY in round 1b (owner sitting D9): reported per replicate with the item "
            "ids, and NOT a term in the verdict rating. The pooled any-replicate rule is "
            "`control_leakage` (schema-1), kept unchanged."
        ),
    }


def score_pack(
    pack: list[dict],
    labels: list[dict],
    raw_rows: list[dict],
    *,
    k: int,
    overlay: dict[str, str],
    directional_family_n: int = DIRECTIONAL_FAMILY_N,
) -> dict:
    """The scored body written to ``scope/scored.json`` (minus the runner's stamps).

    ``directional_family_n`` is `[scope].directional_family_n` `[M10]`: the caller passes the
    PINNED value so the scorer's "which cells are directional" and the scorecard's "n < …"
    sentence read one number. It was 10 hard-coded here and `bars.scope_value(...)` there, so
    moving the pinned bar would have relabelled nothing while changing what the scorecard SAID
    the label meant.
    """
    label_by_item = {str(r.get("item_id")): r for r in labels}
    slots, dropped_slots = _claims_by_item_slots(raw_rows, k)
    claims_by_item = {iid: [per[r] for r in sorted(per)] for iid, per in slots.items()}
    _failed, n_errors, n_unresolved = _failed_slots(raw_rows)
    majority = math.ceil(k / 2)

    scores: list[ItemScore] = []
    for item in pack:
        item_id = str(item.get("item_id"))
        label_row = label_by_item.get(
            item_id, {"labels": [], "negative_advisory": [], "uncertain": []}
        )
        replicates = claims_by_item.get(item_id)
        if replicates is None:
            replicates = [[] for _ in range(k)]
        scores.append(score_item(item, label_row, replicates, overlay))

    # --- recall: a label is RECALLED when it was hit in >= ceil(n_present/2) replicates ----
    labels_total = hits_total = 0
    fam_labels: Counter = Counter()
    fam_hits: Counter = Counter()
    lang_labels: Counter = Counter()
    lang_hits: Counter = Counter()

    # --- symmetry: both variants, pooled over labels -----------------------------------
    agree_matched = total_matched = 0
    agree_all = total_all = 0

    grounded = inflection = fabricated = negatives = 0
    unmappable_misses = excluded = excluded_labels = ambiguous = ungrounded = 0
    rules: Counter = Counter()
    unmappable_keys: Counter = Counter()
    controls = leaks = 0
    items_scope = items_anchor = 0
    presence_ge1 = presence_all = 0
    cond_pairs = cond_agree = cond_agree_empty = 0
    b_slots = b_entity = b_attribute = b_entity_first = 0
    scope_keys_dropped = scope_none_stripped = 0
    anchor_items: list[str] = []

    for score in scores:
        scope_keys_dropped += int(score.counters.get("scope_keys_dropped", 0))
        scope_none_stripped += int(score.counters.get("scope_none_stripped", 0))
        rules.update(score.match_rules)
        unmappable_keys.update(score.unmappable_keys)
        unmappable_misses += score.unmappable_misses
        excluded += score.excluded_uncertain
        excluded_labels += score.excluded_labels
        ambiguous += score.ambiguous_claims
        if score.family == "control":
            controls += 1
            leaks += int(score.leaked)
            continue
        items_scope += 1
        if score.family not in CENSUS_EXCLUDED_FAMILIES:
            # The B4 bucket is a SCOPE-item reading; the anchor family is a W2 extraction leg.
            b_slots += score.b_slots
            b_entity += score.b_slots_entity
            b_attribute += score.b_slots_attribute
            b_entity_first += score.b_slots_entity_first
        if score.family == "w2-anchor":
            items_anchor += 1
            anchor_items.append(score.item_id)
        grounded += score.grounded_values
        inflection += score.inflection_values
        fabricated += score.fabricated_values
        negatives += score.negative_violations
        ungrounded += score.hits_ungrounded
        item_majority = math.ceil(max(score.replicates_scored, 1) / 2)
        for idx, n_hits in enumerate(score.hit_by_label):
            labels_total += 1
            fam_labels[score.family] += 1
            lang_labels[score.language] += 1
            if n_hits >= item_majority:
                hits_total += 1
                fam_hits[score.family] += 1
                lang_hits[score.language] += 1
            a, t = symmetry_pairs(score.scope_sets_by_label[idx])
            agree_all += a
            total_all += t
            # R6/M6: `symmetry` restricts to labels a claim ANCHOR-matched at least once —
            # including labels whose every match carried only unmappable keys (∅ set).
            if score.matched_by_label[idx]:
                agree_matched += a
                total_matched += t
            # --- metric B + symmetry_conditional (round 1b, plan §2.1) ------------------
            if score.family not in CENSUS_EXCLUDED_FAMILIES:
                flags = score.anchored_by_label[idx]
                if any(flags):
                    presence_ge1 += 1
                    presence_all += int(all(flags))
                sets = score.scope_sets_by_label[idx]
                for i in range(len(flags)):
                    for j in range(i + 1, len(flags)):
                        if not (flags[i] and flags[j]):
                            continue
                        cond_pairs += 1
                        if sets[i] == sets[j]:
                            cond_agree += 1
                            cond_agree_empty += int(not sets[i])

    grounded_total = grounded + inflection
    precision_den = grounded_total + fabricated + negatives
    return {
        "emission_recall": {
            "pooled": _ratio(hits_total, labels_total),
            "majority_of_k": majority,
            "by_family": {
                fam: _ratio(fam_hits[fam], fam_labels[fam]) for fam in sorted(fam_labels)
            },
            "by_language": {
                lang: _ratio(lang_hits[lang], lang_labels[lang]) for lang in sorted(lang_labels)
            },
            # Round 1b `[B2]`: the number is kept and REPORTED, never gated. It is agreement
            # with a closed key vocabulary neither arm was ever shown, so its structural
            # ceiling on this pack is ~0.1 — a floor set against it measures the pack.
            "note": "vocabulary agreement; ceiling ~= 0.1; REPORTED, never gated [B2]",
        },
        "emission_precision": _ratio(grounded_total, precision_den),
        # The un-tolerant reading: `ru-inflect`-grounded values counted as fabrications. A
        # reader who distrusts R1 reads THIS number; the headline reads the one above.
        "emission_precision_verbatim": _ratio(grounded, precision_den),
        "emission_precision_terms": {
            "grounded": grounded_total,
            "grounded_verbatim": grounded,
            "grounded_inflection_near": inflection,
            "fabricated": fabricated,
            "negative_violations": negatives,
            # The review's requested split, stated where it cannot mislead: `inflection_near`
            # is scored GROUNDED under R1 and is broken out only so the tolerance's weight on
            # the numerator is visible; `absent` is the failure side of the fraction.
            "fabricated_split": {"absent": fabricated, "inflection_near": inflection},
            "definition": (
                "grounded = the emitted scope VALUE occurs in the item text, verbatim after "
                "normalisation or under the pre-registered ru-inflect fold (R1); fabricated = "
                "in neither form."
            ),
        },
        "symmetry": _ratio(agree_matched, total_matched),
        "symmetry_all_labels": _ratio(agree_all, total_all),
        "symmetry_terms": {
            "agreeing_pairs": agree_matched,
            "total_pairs": total_matched,
            "agreeing_pairs_all_labels": agree_all,
            "total_pairs_all_labels": total_all,
            "definition": (
                "fraction of replicate PAIRS agreeing on the canonical scope SET for an "
                "expected fact; the EMPTY set counts as a set [B1]; a set member is "
                "(canonical key, ru-inflect-folded value) so byte differences are not "
                "disagreements (R5, OI-69). `symmetry_all_labels` is the design-literal "
                "number (§1.3 step 4, 'for each expected fact') and is the one bars.toml "
                "names [N-3]; `symmetry` restricts to labels some claim ANCHOR-matched at "
                "least once (R6), which is the more forgiving reading."
            ),
        },
        "control_leakage": _ratio(leaks, controls),
        # ---------------------------------------------------- round 1b (schema 2) additions
        "schema": SCHEMA,
        "metric_a": collision_census(pack, slots),
        "metric_b": {
            "presence_stability": _ratio(presence_all, presence_ge1),
            "n": {
                "labels_anchored_all_replicates": presence_all,
                "labels_anchored_ge1_replicate": presence_ge1,
            },
            "definition": (
                "labels anchored in ALL present replicates / labels anchored in >= 1 (n = the "
                "denominator, a count of LABELS, not of replicate pairs [X7]). 'All' means all "
                "replicates that RAN for the item (R8): a dropped slot REMOVES a replicate "
                "from the bar, which makes the bar EASIER, so this number must be read beside "
                "n.replicate_slots_dropped (a label anchored in one replicate reads 0.0 with "
                "k=3 present and 1.0 if the other two slots were dropped)."
            ),
            "movers": (
                "(a) claim-set stability across passes — the property. (b) With --rotate it "
                "ALSO measures batch-context sensitivity (production's condition), so a "
                "fixed-batch w1 reading is NOT on this scale and is never compared with it; "
                "and it does not penalise SILENCE. (c) Ceiling 1.0, reachable by emitting only "
                "easy facts — which is why the rating is a CONJUNCTION with the realcorpus "
                "floor recall (verdict rule 4)."
            ),
        },
        "symmetry_conditional": _ratio(cond_agree, cond_pairs),
        "symmetry_conditional_terms": {
            "pairs_both_anchored": cond_pairs,
            "agreeing_pairs": cond_agree,
            "agreeing_pairs_empty_empty": cond_agree_empty,
            "empty_empty_share_of_agreement": _ratio(cond_agree_empty, cond_agree),
            "definition": (
                "agreement on the canonical scope SET given a claim ANCHOR-matched in BOTH "
                "replicates of the pair. REPORTED with its ∅/∅ share (w1: 262/320 incumbent, "
                "194/309 candidate) and never gated alone: it does not penalise silence, and "
                "most of its agreement is two passes both emitting nothing."
            ),
            "movers": (
                "(a) Model property: stability of the emitted scope SET across passes, given "
                "the fact was found in both — the determinism half of the scope habit. "
                "(b) What else moves it: SILENCE above all (∅/∅ is 0.82 of incumbent and 0.63 "
                "of candidate agreement on w1, so an arm that emits nothing scores 1.0); the "
                "alias overlay's coverage (an unmapped key folds to ∅ and manufactures "
                "agreement); the R5 ru-inflect fold; and, with --rotate, batch context. "
                "(c) Ceiling 1.0 — reachable by emitting NO scope at all — floor 0.0. Because "
                "its ceiling is reachable by the failure mode it is meant to catch, it is "
                "REPORTED beside its ∅/∅ share and never read alone."
            ),
        },
        "discriminator_in_entity_rate": _ratio(b_entity, b_slots),
        "discriminator_in_entity_terms": {
            "b_slots": b_slots,
            "in_entity_surface": b_entity,
            "in_attribute_surface": b_attribute,
            "not_captured": b_slots - b_entity - b_attribute,
            "in_entity_surface_first_claim": b_entity_first,
            "definition": (
                "over (label, replicate) slots where a claim ANCHOR-matched and NO anchored "
                "claim emitted any scope, the fraction of slots where ANY anchored claim "
                "carries the label's discriminator in entity_surface (the investigation's B4 "
                "bucket). Emitted reading on w1: 173/241 = 0.718 incumbent, 109/120 = 0.908 "
                "candidate. The investigation's FIRST-CLAIM form reads 160/241 and 100/120 "
                "and is emitted separately as `in_entity_surface_first_claim`. It is metric "
                "A's largest STATED confound: a model with this habit mints a fragmented "
                "entity in production, not a tension, so it scores 0 collisions without "
                "having emitted any scope."
            ),
            "movers": (
                "(a) Model property: the discriminator-in-entity habit — writing the "
                "condition into the entity name instead of into a scope field. "
                "(b) What else moves it: `_surface_carries`' substring/`value_matches` "
                "predicate (a looser predicate raises it), the label's discriminator WORDING, "
                "and n = b_slots, which is itself an arm-dependent count (w1 241 incumbent / "
                "120 candidate) — so the two arms' rates rest on different denominators. "
                "(c) Range 0.0-1.0, and 1.0 is NOT good: it means every unscoped slot would "
                "fragment an entity in production. REPORT-ONLY, never a rating term."
            ),
        },
        "leakage": leakage_per_replicate(pack, slots),
        "anchor_items": sorted(anchor_items),
        "incomplete": bool(n_unresolved),
        "n": {
            "labels": labels_total,
            "labels_excluded_uncertain": excluded,
            "labels_excluded_by_uncertain_anchor": excluded_labels,
            "items_scope": items_scope,
            "items_control": controls,
            "items_anchor": items_anchor,
            "replicates": k,
            "replicate_slots_dropped": dropped_slots,
            "error_rows": n_errors,
            "error_rows_unresolved": n_unresolved,
        },
        # §1.5 statistical honesty: a family cell below `directional_family_n` expected facts
        # is DIRECTIONAL
        # ONLY, and every scorecard must say so. Families with no labels at all (control,
        # w2-anchor) are listed too — they carry no recall cell to read.
        "directional_families": sorted(
            {s.family for s in scores if s.family}
            - {f for f in fam_labels if fam_labels[f] >= directional_family_n}
        ),
        "directional_family_n": int(directional_family_n),
        "counters": {
            "match_rules": dict(sorted(rules.items())),
            "unmappable_keys": dict(sorted(unmappable_keys.items())),
            "unmappable_misses": unmappable_misses,
            "scope_keys_dropped": scope_keys_dropped,
            "scope_none_stripped": scope_none_stripped,
            "ambiguous_claims": ambiguous,
            "hits_ungrounded": ungrounded,
        },
        "trust_label": TRUST_SCOPE,
        "load_note": LOAD_NOTE,
    }
