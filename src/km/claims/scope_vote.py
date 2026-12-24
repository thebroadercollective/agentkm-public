"""Scope vocabulary + extract-side scope vote + polarity-fold primitives (session 27).

ONE home for three related deterministic mechanisms, all pure functions (no DB, no model):

* **Scope vocabulary + canonicalizer** (design §1.1): the frozen scope-key enum (the 16
  ``v1-scope.md`` standard keys + the W2 gold keys + live-data candidates, ≤ 24 total), the
  alias map (map-don't-reject), and :func:`canonicalize_scope` — the single stage-time
  choke point that also covers the salvage path (which always validates against the BASE
  schema, so salvaged off-vocabulary scopes are canonicalized here like everything else).
* **Scope-blind claim identity + the vote** (design §2): :func:`scope_blind_key` and
  :func:`_pick_one_to_many` are the OI-144 A/B semantics, LIFTED from
  ``eval/tools/tension_counterfactual.py`` so the shipped vote and the offline scorer can
  never fork (both eval tools re-import from here; the cross-module identity assertion in
  ``tests/unit/eval_tools/test_oi144_ab_score.py`` is anchored to this module).
  :func:`apply_scope_vote` is the extract-prepare vote + re-mint/merge step (order pinned
  by design §2/§8-4: reattribution → vote → re-mint).
* **Negation machinery** (design §3 C2): :data:`NEG_TOKENS` / :func:`has_neg_token` (the
  word-boundary RU/EN census list, boundary-ANYWHERE — leading-only was refuted at 61%
  coverage) and :func:`eff_polarity`, the identity-only effective polarity implementing the
  design's four-cell truth table. ⚠ Direction (review G1): token-carriers fold to
  **'affirms'** — this deliberately INVERTS the census memo's superseded formula (the memo
  carries an erratum pointing at the design doc §3, which is the single normative statement).

Everything here ships DARK: the config flags (``[extraction] scope_vocabulary_enforced`` /
``scope_vote_enabled`` / ``scope_enforcement_world``, ``[resolution] polarity_fold_enabled``)
default OFF, and with them off no caller reaches these functions on a production path.
"""

from __future__ import annotations

import collections
import json
import re
from collections.abc import Iterable
from dataclasses import replace

from km.claims.identity import claim_id, recompute_value

# ---------------------------------------------------------------------------
# scope-key vocabulary (design §1.1 — frozen at ≤ 24 keys, grammar-cost-checked in G-J)
# ---------------------------------------------------------------------------

#: The frozen scope-key enum: the 16 standard keys of ``prompts/extractor/v1-scope.md:83-85``
#: (the D-IMPL-118 measured winner) + the W2 gold-key mandatory additions (``leg``, ``cargo``,
#: ``stow``, ``plug`` — without them arms A1/A2 are structurally forced to mismatch ~92% of
#: gold scope keys) + the ``none`` sentinel (A2's required-presence arm, World G) + the
#: live-data candidates that entered the ENUM rather than the alias table (``duty``,
#: ``history``, ``immunocompromised``; ``configuration`` maps instead — see the alias map).
#: Exactly 24 — the design's ceiling. Sorted, so the schema enum is deterministic.
SCOPE_KEYS: tuple[str, ...] = (
    "age_group",
    "algorithm",
    "cargo",
    "condition",
    "date",
    "dose",
    "duty",
    "event",
    "example",
    "history",
    "immunocompromised",
    "leg",
    "level",
    "location",
    "mode",
    "model",
    "none",
    "period",
    "phase",
    "plug",
    "source",
    "stow",
    "vaccination_history",
    "year",
)

#: Alias map (map-don't-reject, design §1.0 World V / §1.1): every synonym the prompt's rule 2
#: forbids maps onto its standard key, so an off-vocabulary emission is RENAMED, never dropped,
#: whenever a listed alias covers it. Keys not in the enum and not aliased are dropped WITH an
#: audit counter (:func:`canonicalize_scope`) — never silently.
#:
#: **17 entries: the 10 session-27 originals + the 7 OI-207 Lever-A "A-small" (L1) natural
#: labels** (session-34 build of ``docs/plans/session-30/oi207-natural-label-scope-analysis.md``
#: §3.1/§4 "land A-small first"; D-IMPL forthcoming). The seven are the W-render natural labels
#: the extractor actually emits, gold-verified against ``eval/synthetic-run/worldspec-w2.json``
#: and enumerated by the census ``eval/tools/oi207_scope_census.py`` (``LEVER_L1_ALIASES``).
#: Census-measured blast radius over the run corpus, pinned here as the provenance of the
#: change: **6,082 claims rescued** from scope-blind ``{}`` (28.7 % of the measured loss),
#: **6,558 claim_id re-mints** (3.6 % of all claims, contained by :func:`apply_scope_vote`'s
#: merge path) and **0 new alias collisions** — the best rescue-per-risk ratio of the three
#: levers censused. ``duty`` is deliberately EXCLUDED: it is a member of the frozen enum in its
#: own right while also being the W renderer's ENGLISH label for ``mode``, so aliasing it is a
#: freeze change and an owner call (analysis blocker B1). The extract-side and compare-side
#: (``km.claims.compare.SCOPE_KEY_ALIASES``) tables also fork on ``season`` — blocker B2,
#: filed as OI-218; the L1 keys are disjoint from the compare table and reconciled by test.
#:
#: ⚠ **The lever is DARK.** Nothing on a production path reaches this table with the G3 flags
#: off: ``extract.py`` gates the :func:`canonicalize_scope` call on ``[extraction]
#: scope_vocabulary_enforced`` / ``scope_vote_enabled``, both ``false``. The flip is a future
#: A/B (G-S1..G-J plus the §3.1 false-tension-delta gate), bundled with the G3 flip.
#:
#: Kept a plain module-global ``dict`` literal ON PURPOSE — the census's ``alias_overlay``
#: contextmanager mutates it in place, so it must not become frozen or computed.
SCOPE_KEY_ALIASES: dict[str, str] = {
    "config": "condition",
    "configuration": "condition",
    "country": "location",
    "place": "location",
    "region": "location",
    "season": "period",
    "state": "location",
    "target_dose": "dose",
    "time": "date",
    "timeframe": "period",
    # --- OI-207 Lever-A L1 (session 34): the 7 W-render natural labels, RU + EN ---
    "режим": "mode",
    "груз": "cargo",
    "плечо": "leg",
    "укладка": "stow",
    "stowage": "stow",
    "power": "plug",
    "питание": "plug",
}


def _stringify_scope_value(value) -> str:
    """Scope values are typed as strings in the constrained variant (design F9); the
    canonicalizer stringifies scalars (``1`` → ``"1"``) so cross-vintage ``{"dose": 1}`` vs
    ``{"dose": "1"}`` cannot read scope-incompatible after canonicalization. Booleans take the
    canonical English token; a non-scalar (dict/list — the model should never emit one, but
    map-don't-reject applies) collapses to its canonical JSON."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    return _canon(value)


def canonicalize_scope(scope: dict | None, counters: dict | None = None) -> dict:
    """The §1.1 alias/value canonicalization — the ONE choke point (design §1.0).

    Key handling: an in-vocabulary key passes; an aliased key is RENAMED onto its standard
    key; anything else is DROPPED with the ``scope_keys_dropped`` audit counter bumped
    (map-don't-reject: renaming beats rejection, dropping beats silent passthrough). Keys are
    casefolded before lookup (the enum is lowercase English by the canonical-token policy).
    A ``None`` value carries no condition and drops like an unmappable key. Values are
    stringified per :func:`_stringify_scope_value`. When an alias collides with an already-
    present standard key, first writer wins (deterministic over sorted input keys) and the
    losing value's drop is COUNTED (review H5 — never silently).

    The ``none`` SENTINEL is STRIPPED (session-28 freeze review finding 1): it means "no
    scoping condition applies" (A2's forced-presence sentinel, design §1.0/§6) and must
    never become a stored canonical key participating in identity keys — ``{"none": …}`` ≡
    ``{}`` at staging, in the vote, and in G-S2 scoring (which scores through this
    function). Counted as ``scope_none_stripped``, NOT as a drop: stripping the sentinel is
    the sentinel working, not an off-vocabulary loss.
    """
    out: dict = {}
    for raw_key in sorted(scope or {}, key=str):
        value = (scope or {})[raw_key]
        key = str(raw_key).strip().casefold()
        if key == "none":
            if counters is not None:
                counters["scope_none_stripped"] = counters.get("scope_none_stripped", 0) + 1
            continue
        key = key if key in _SCOPE_KEY_SET else SCOPE_KEY_ALIASES.get(key)
        if key is None or value is None or key in out:
            if counters is not None:
                counters["scope_keys_dropped"] = counters.get("scope_keys_dropped", 0) + 1
            continue
        out[key] = _stringify_scope_value(value)
    return out


_SCOPE_KEY_SET = frozenset(SCOPE_KEYS)


# ---------------------------------------------------------------------------
# scope-blind claim identity + the 1-to-many pick (lifted from tension_counterfactual)
# ---------------------------------------------------------------------------


def _canon(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def scope_blind_key(claim: dict) -> tuple:
    """The A/B claim matcher: ``extract._proxy_key`` MINUS its ``canonical_scope`` element.

    The shipped ``_proxy_key`` deliberately includes ``canonical_scope(scope)`` (M2a), which
    makes it unusable here — scope is exactly what the arms change, so every scope change
    would read as a brand-new claim. This is the scope-blind sibling specified in
    instrumentation report §3.6: entity surface (casefolded), attribute token
    (``attribute_hint`` when it resolved, else the surface), the deterministically
    recomputed value token off the pass-stable ``value_raw``, modality, polarity.

    Span agreement is NOT in the key (it is not an equality relation); pass
    ``span_jaccard_min`` to ``tension_counterfactual.graft_scope`` to gate candidates on it.
    """
    ent = claim.get("entity_surface") or str(claim.get("entity_id") or "")
    hint = claim.get("attribute_hint")
    attr = hint if hint and hint != "new" else (claim.get("attribute_surface") or "")
    if not attr:
        attr = str(claim.get("attribute_id") or "")
    rv = recompute_value(claim.get("value_type") or "", claim.get("value_raw"))
    value_token: tuple = (
        ("rv", rv) if rv is not None else ("raw", (claim.get("value_raw") or "").casefold())
    )
    return (
        ent.casefold(),
        attr,
        value_token,
        claim.get("modality"),
        claim.get("polarity"),
    )


def _pick_one_to_many(baseline: dict, candidates: list[dict]) -> dict:
    """Plan Task-2 1-to-many rule: value_norm match → modal scope → non-empty on a tie.

    Final tiebreak (MINOR-5): when several DISTINCT non-empty scopes remain modal, take the
    lexicographically smallest canonical-JSON serialization. Input order must never decide a
    graft — arm claims arrive in JSONL/pass order, so an order-dependent pick would make a
    replicate's census depend on how its file happened to be written.
    """
    exact = [
        c for c in candidates if _canon(c.get("value_norm")) == _canon(baseline.get("value_norm"))
    ]
    pool = exact or candidates
    if len(pool) == 1:
        return pool[0]
    counts = collections.Counter(_canon(c.get("scope") or {}) for c in pool)
    top = max(counts.values())
    modal = [c for c in pool if counts[_canon(c.get("scope") or {})] == top]
    if len(modal) > 1:
        non_empty = [c for c in modal if c.get("scope")]
        if non_empty:
            modal = non_empty
    return min(modal, key=lambda c: _canon(c.get("scope") or {}))


# ---------------------------------------------------------------------------
# vote rules (design §2 — a measured A/B choice; both computed OFFLINE for every arm)
# ---------------------------------------------------------------------------


def _weighted_modal_scope(weighted: list[tuple[dict, int]]) -> dict:
    """Modal scope over ``(scope, weight)`` pairs, with ``_pick_one_to_many``'s tie chain:
    modal → non-empty on a tie → lexicographically smallest canonical JSON (MINOR-5 — input
    order must never decide a vote)."""
    counts: collections.Counter = collections.Counter()
    by_canon: dict[str, dict] = {}
    for scope, weight in weighted:
        key = _canon(scope or {})
        counts[key] += max(1, int(weight))
        by_canon.setdefault(key, scope or {})
    top = max(counts.values())
    modal = [k for k, n in counts.items() if n == top]
    if len(modal) > 1:
        non_empty = [k for k in modal if by_canon[k]]
        if non_empty:
            modal = non_empty
    return by_canon[min(modal)]


def vote_majority(weighted: list[tuple[dict, int]]) -> dict:
    """Majority rule: the modal scope across the fact's sightings wins — empty ``{}`` is a
    first-class candidate (the census's "scoped > half of emissions" reading: scope wins only
    when it out-sights the empty emissions). Measured ceiling on current v1 outputs: 5/30
    asymmetric poles (§0)."""
    return _weighted_modal_scope(weighted)


def vote_prefer_non_empty(weighted: list[tuple[dict, int]]) -> dict:
    """Prefer-non-empty rule (the ``_pick_one_to_many`` tie chain, promoted to the vote): a
    single scoped sighting beats any number of empty ones; among non-empty scopes the modal
    one wins. Maximizes clearance (13/30 vs 5/30) but lets one hallucinated scoped pass win —
    G-S2 arbitrates the trade."""
    non_empty = [(s, w) for s, w in weighted if s]
    return _weighted_modal_scope(non_empty) if non_empty else {}


#: The configured vote rule registry (``[extraction] scope_vote_rule``).
VOTE_RULES = {
    "majority": vote_majority,
    "prefer_non_empty": vote_prefer_non_empty,
}


# ---------------------------------------------------------------------------
# the H3 same-pass guard (design §6 "Known loss class", code-review H3)
# ---------------------------------------------------------------------------


def same_pass_distinct_scopes(members: Iterable[tuple[dict, Iterable[int]]]) -> bool:
    """Design §6 H3 detector, the vote's same-pass guard predicate — ONE home; the offline
    scorer (``eval/tools/scope_ab_score.py``) imports THIS function for both its vote
    replay and its H3 census, so the measured cells can never fork from shipped semantics.

    Takes ``(canonical_scope, sighting_passes)`` pairs for one ``scope_blind_key`` vote
    group. True iff there EXISTS a pass number in which two members with DISTINCT
    NON-EMPTY canonical scopes were both sighted: two table rows with equal values and
    discriminating scope keys (``{model: X}`` vs ``{model: Y}``) emitted in the same pass
    are TWO FACTS, not scope-jitter of one — a vote would force one winner and drop a true
    claim. Empty scopes never trigger it (empty-vs-scoped in one pass is exactly the
    jitter class the vote exists to fix), and distinctness is judged AFTER
    canonicalization (alias-mapped spellings of one scope are one variant).
    """
    scopes_by_pass: dict[object, set[str]] = {}
    for canon_scope, passes in members:
        if not canon_scope:
            continue
        blob = _canon(canon_scope)
        for p in passes or ():
            seen = scopes_by_pass.setdefault(p, set())
            seen.add(blob)
            if len(seen) >= 2:
                return True
    return False


# ---------------------------------------------------------------------------
# the extract-prepare vote + re-mint/merge step (design §2, review F6)
# ---------------------------------------------------------------------------


def _claim_key_fields(claim) -> dict:
    """The StagedClaim fields :func:`scope_blind_key` reads, as the dict shape it expects."""
    return {
        "entity_surface": claim.entity_surface,
        "attribute_surface": claim.attribute_surface,
        "attribute_hint": claim.attribute_hint,
        "value_type": claim.value_type,
        "value_raw": claim.value_raw,
        "modality": claim.modality,
        "polarity": claim.polarity,
    }


def apply_scope_vote(
    staged_by_chunk: dict,
    *,
    rule: str = "majority",
    vote: bool = True,
    canonicalize: bool = True,
) -> tuple[dict, dict]:
    """The extract-prepare scope vote + explicit re-mint/merge (design §2, review F6).

    Runs AFTER all saturation passes and after sibling reattribution (order §8-4:
    reattribution → vote → re-mint). Takes ``SaturationResult.staged_by_chunk``
    (chunk_id → converged ``StagedClaim`` list, each carrying ``sighting_passes``) and:

    1. groups the doc's staged claims per-fact by :func:`scope_blind_key` (the vote is
       per-FACT — it cannot enforce symmetry across a tension pair, design F4);
    2. canonicalizes every member's scope (§1.1 alias map + drop-with-counter + value
       stringify) when ``canonicalize`` (== ``scope_vocabulary_enforced``) — the one choke
       point that also covers salvage-recovered claims;
    3. when ``vote`` (== ``scope_vote_enabled``), rewrites every member's scope to the
       group winner under ``rule``, each member weighted by its sighting count (a scope
       variant sighted in 4 passes outweighs one sighted in 1 — the converged claims stand
       in for the per-pass emissions the census counted) — UNLESS the group trips the H3
       same-pass guard (:func:`same_pass_distinct_scopes`): distinct non-empty canonical
       scopes co-sighted in one pass read as TWO FACTS, so the group is SKIPPED (no
       rewrite, no re-mint/merge beyond canonicalization — exactly the vote-off path for
       its members) and counted in ``groups_same_pass_skipped``, never silently;
    4. recomputes ``claim_id`` over the rewritten scope, and MERGES colliding accumulators:
       pass-sets union, payload claim lists dedupe by NEW claim_id, sighting counts recount
       from the merged pass-set. The collapse is CORRECT — post-canonicalization they are
       one assertion — and resolve receives one staged row per assertion. The surviving
       representative is deterministic: largest original pass-set, then smallest original
       claim_id (input order must never decide it).

    Provenance: spans/quote/value_raw untouched; scope is model output; the re-mint happens
    pre-claim_id-persistence, respecting the PK/FK contract.

    Returns ``(new_staged_by_chunk, stats)`` where stats is the per-doc
    ``extract.scope_vote`` audit shape: ``{facts_voted, members_rewritten, merged_claims,
    groups_same_pass_skipped, rule}`` (+ the ``scope_keys_dropped`` canonicalizer
    counter); ``facts_voted`` counts groups the vote ACTED on — guard-skipped groups are
    in ``groups_same_pass_skipped`` instead. Never mutates its input.
    """
    stats: dict = {
        "facts_voted": 0,
        "members_rewritten": 0,
        "merged_claims": 0,
        "groups_same_pass_skipped": 0,
        "rule": rule if vote else None,
        "scope_keys_dropped": 0,
    }
    if not vote and not canonicalize:
        return staged_by_chunk, stats
    # Resolve the rule only when voting (review H6): a typo'd `scope_vote_rule` must not
    # hard-fail a canonicalize-only run that never dispatches it.
    rule_fn = VOTE_RULES[rule] if vote else None

    # Doc-wide per-fact grouping (cross-pass data converged; cross-chunk members share a fact
    # but re-mint per-chunk — claim_id hashes the owning chunk, so merges are chunk-local).
    members: list[dict] = []  # {"chunk_id", "claim", "key", "canon_scope"}
    groups: dict[tuple, list[dict]] = {}
    for chunk_id, claims in staged_by_chunk.items():
        for claim in claims:
            canon_scope = (
                canonicalize_scope(claim.scope, stats) if canonicalize else dict(claim.scope or {})
            )
            m = {"chunk_id": chunk_id, "claim": claim, "canon_scope": canon_scope}
            members.append(m)
            groups.setdefault(scope_blind_key(_claim_key_fields(claim)), []).append(m)

    if rule_fn is not None:  # ⇔ `vote` — rule_fn is resolved above only when voting
        for group in groups.values():
            if same_pass_distinct_scopes(
                (m["canon_scope"], m["claim"].sighting_passes or []) for m in group
            ):
                # H3 same-pass guard: ≈ two facts — skip the vote; members keep their own
                # (canonicalized) scopes, exactly as if the vote were off for this group.
                stats["groups_same_pass_skipped"] += 1
                for m in group:
                    m["target_scope"] = m["canon_scope"]
                continue
            stats["facts_voted"] += 1
            winner = rule_fn(
                [(m["canon_scope"], len(m["claim"].sighting_passes or [1])) for m in group]
            )
            for m in group:
                m["target_scope"] = winner
    else:
        for m in members:
            m["target_scope"] = m["canon_scope"]

    # Re-mint + merge, preserving each chunk's original claim order (first occurrence wins
    # the slot; the representative within a collision is chosen deterministically below).
    out: dict = {}
    accum: dict = {}  # (chunk_id, new_claim_id) -> {"claim","passes","order","rep_rank"}
    order = 0
    for m in members:
        claim = m["claim"]
        new_scope = m["target_scope"]
        if _canon(new_scope) != _canon(claim.scope or {}):
            stats["members_rewritten"] += 1
        new_cid = claim_id(
            m["chunk_id"],
            claim.char_start,
            claim.char_end,
            claim.entity_surface,
            claim.attribute_surface,
            claim.value_raw,
            claim.modality,
            claim.polarity,
            new_scope,
        )
        passes = set(claim.sighting_passes or [])
        # rep_rank: MOST passes wins, then the smallest ORIGINAL claim_id — deterministic
        # regardless of input order (mirrors _pick_one_to_many's MINOR-5 discipline).
        rank = (-len(passes), str(claim.claim_id))
        slot = accum.get((m["chunk_id"], new_cid))
        if slot is None:
            accum[(m["chunk_id"], new_cid)] = {
                "claim": claim,
                "scope": new_scope,
                "cid": new_cid,
                "passes": passes,
                "order": order,
                "rank": rank,
            }
            order += 1
        else:
            stats["merged_claims"] += 1
            slot["passes"] |= passes  # pass-set union
            if rank < slot["rank"]:
                slot["claim"], slot["rank"] = claim, rank

    for (chunk_id, _cid), slot in sorted(accum.items(), key=lambda kv: kv[1]["order"]):
        merged = replace(
            slot["claim"],
            claim_id=slot["cid"],
            scope=slot["scope"],
            # sighting recount from the MERGED pass-set (Tier-1 semantics preserved).
            sighting_passes=sorted(slot["passes"]),
        )
        out.setdefault(chunk_id, []).append(merged)
    # chunks that converged with zero claims keep their (empty) entry — payload assembly
    # drives over aux_by_chunk ∪ staged_by_chunk, but never surprise a caller here.
    for chunk_id in staged_by_chunk:
        out.setdefault(chunk_id, [])
    return out, stats


# ---------------------------------------------------------------------------
# negation machinery (design §3 C2 — identity-only effective polarity)
# ---------------------------------------------------------------------------

#: The census RU/EN negation token list (``negation-position-census.md``): word-boundary,
#: ANY position (leading-only refuted — 61% coverage; boundary-anywhere matches 5,908/8,699
#: live ``negates`` claims). The 32.1% of ``negates`` that encode negation lexically without
#: a listed token ("prohibited", «запрещено») are deliberately OUT of scope for the fold —
#: no token, no double-encoding ambiguity. NOT config-listed (design G7/F10): eval tools
#: import THIS constant, so a threaded-config divergence is impossible.
NEG_TOKENS: tuple[str, ...] = (
    "не",
    "нет",
    "not",
    "no",
    "does not",
    "do not",
    "did not",
    "cannot",
    "never",
    "none",
    "neither",
    "without",
    "без",
)

#: Word-boundary matcher over NEG_TOKENS (lookarounds, not ``\b``, so the G8a edge can be
#: expressed): ``no`` immediately followed by ``.`` or a digit does NOT match ("No. 123" is
#: a numbering token, not a negation; digits are already blocked by the trailing ``(?!\w)``,
#: the dot needs the explicit lookahead). Multi-word tokens are subsumed by their "not"/"no"
#: heads but kept in NEG_TOKENS as the census-documented list.
_NEG_TOKEN_RE = re.compile(
    r"(?<!\w)(?:"
    r"не|нет|без|not|cannot|never|none|neither|without|"
    r"does\s+not|do\s+not|did\s+not|"
    r"no(?!\.)"
    r")(?!\w)",
    re.IGNORECASE,
)


def has_neg_token(value_raw: str | None) -> bool:
    """True iff ``value_raw`` carries a word-boundary RU/EN negation token ANYWHERE (census
    §"Design consequence" data; G8a "No."/"no<digit>" edge excluded)."""
    if not value_raw:
        return False
    return _NEG_TOKEN_RE.search(value_raw) is not None


def eff_polarity(polarity: str, value_raw: str | None) -> str:
    """Effective polarity FOR IDENTITY ONLY (design §3 C2, four-cell truth table):

    ============  =============  ============
    polarity      has_neg_token  eff_polarity
    ============  =============  ============
    affirms       no             affirms   (genuine positive)
    affirms       yes            affirms   (the LEGAL statement-of-absence form)
    negates       yes            affirms   (the double-encoded class joins its legal twin)
    negates       no             negates   (proper negation)
    ============  =============  ============

    ⚠ This DELIBERATELY INVERTS the census memo's superseded ``eff='negates' if (negates or
    has_neg)`` formula (review G1; the memo carries an erratum): folding to 'affirms' aligns
    identity with C1's post-re-extraction semantics AND keeps the contradict XOR minting a
    genuine ``affirms+true`` vs folded ``negates+false`` contrast instead of suppressing it.
    Claims-table rows, ``claim_id`` and ``value_raw`` are untouched — this is comparison
    identity, like casefolding.
    """
    return "affirms" if has_neg_token(value_raw) else polarity
