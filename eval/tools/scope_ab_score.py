#!/usr/bin/env python3
"""Session-28 factorial scope/polarity A/B scorer (plan D3).

Consumes the campaign's driver-output JSONL trees for FIVE runs (A0 ×3 replicates, A1, A2 —
plan D4) plus the campaign manifest, and renders the design-§6 gate set
(G-S1/G-S2/G-S3/G-P/G-J + the H3 same-pass census) into a scorecard JSON+MD.

READ-ONLY. No DB, no model calls, no network.

Reuse discipline (plan D3, verbatim)
------------------------------------
* Every vote/fold/canonicalization formula is IMPORTED from ``km.claims.scope_vote``
  (``canonicalize_scope``, ``scope_blind_key``, ``VOTE_RULES``, ``eff_polarity``,
  ``has_neg_token``, ``SCOPE_KEYS``) — never copied.
* The session-16 instruments are IMPORTED from ``oi144_ab_score``: ``load_runs`` (the driver
  record contract at oi144_ab_score.py:11-33), ``gate_g4`` / ``compare_metric`` (G-S3),
  ``vocabulary_compliance`` (called with ``standard=SCOPE_KEYS`` — the 24-key enum replaces
  the stale 16-key ``STANDARD_SCOPE_KEYS`` HERE, via the function's existing ``standard``
  parameter; ``oi144_ab_score``'s own default behavior is untouched), and ``_guard_stats``.
* Slice-W gold matching reuses ``score_run_gold``'s §2.1 recall predicate
  (``claim_matches_fact`` + ``FactView``) so this scorer and T-G1 agree on what "the arm
  recovered this gold fact" means.

Uniform canonicalization (plan review round-3 finding 5)
--------------------------------------------------------
The offline vote replay, the H3 census and G-S2 apply ``canonicalize_scope`` to ALL THREE
arms' records — A1/A2 staged records arrive already canonical (enforcement on), A0's are
raw, and double application is idempotent (pinned by a unit test) — so cross-arm scope
comparisons never mix canonicalized and raw keyspaces.

Deviations / interpretations recorded on purpose
------------------------------------------------
1. **G-S1 clearance primitive.** A slice-H pair "clears" when the two poles' POST-VOTE
   canonical scopes read ``scope_compatibility != "comparable"`` (the §5.4 classifier the
   contradict XOR routes on) — i.e. the scopes now differentiate the poles. This is the
   graft's semantics applied directly to matched arm claims; the full ``predict_pairs``
   engine replay is NOT rerun here (the pair list already fixes which pairs are the gate's
   unit, and re-minting on anything else is G-P's corpus-wide leg).
2. **G-S1 pole matching** needs the live poles' claim PAYLOADS (the manifest pair list
   carries only claim ids + scopes). Without ``--baseline-claims`` the clearance sub-row is
   PENDING (inputs listed, never a silent omission); predictions and the stratified
   denominators are always computed.
3. **G-S1 predictions are UPPER BOUNDS, excluded from verdict logic** (review finding 3):
   ``scope_compatibility({}, scoped) == "comparable"`` (the §5.4 subset case), so one
   scoped pole never clears a pair — clearance needs BOTH poles differentiated. With
   ``p`` = the arm's post-vote scoped-claim rate on slice-H and ``keep_rate`` = its
   measured scoped-winner-given-a-scoped-member rate under the vote rule: both-empty
   bound = ``p²`` (both poles must gain scopes; P(winners differ) is NOT modeled, hence
   upper bound), asymmetric bound = ``keep_rate × p`` (the scoped pole keeps its scope
   AND the empty pole gains one).
4. **G-P 0-FP check** is the identity-level check on the SHIPPED cluster identity (review
   finding 1): a T-G1 gold pair with a real expected tension whose poles MERGE under the
   fold — ``norm_key(..., fold=True)`` equal while ``fold=False`` unequal — is a
   suppressed contradiction = a false positive of the fold. ``norm_key`` is surface-free
   (value_norm/recompute-based), so cross-language pairs are evaluable; the
   ``scope_blind_key`` basis (surface-keyed, vacuous cross-language) survives only as a
   secondary report row. Text-typed pairs have no cluster key (``norm_key`` → ``None``)
   and are reported not-evaluable, never silently counted safe. The full
   contradict-engine replay over gold is deliberately not duplicated here.
6. **G-S1 stratum basis** (review finding 2): supplied pairs are FILTERED to both poles'
   doc_ids inside the slice-H doc set (pairs without doc ids cannot be filtered — kept
   and counted loudly); the stratum DENOMINATOR classifies RAW pole scopes (the plan's
   65/25/5 census basis — canonical classification measures 72/18/5 because 7 asymmetric
   poles drop their only key), while the clearance measurement itself keeps
   canonicalizing (post-vote scopes).
5. **Whitespace-runaway counting (G-J)** has no first-class driver counter; it is counted
   from ``invalid_reason`` / quarantined-record / manifest-warning text matching
   runaway/whitespace/unparseable, and the basis is printed with the number.

Usage
-----
    python eval/tools/scope_ab_score.py \
        --runs docs/progress/session-28/scope-ab/runs-*.jsonl \
        --campaign-manifest docs/progress/session-28/scope-ab/campaign-manifest.json \
        --w2-worldspec eval/synthetic-run/worldspec-w2.json \
        --contradiction-gold eval/gold/contradiction/pairs.jsonl \
        --out-dir docs/progress/session-28/scope-ab
"""

# OI-487 EXACT-KEY (session 108): imports oi144_ab_score and score_run_gold and inherits their exact keys (eval E14).
# Scope A/B readings rest on them; spot-re-read before citing them again.
# Register: eval/OI487-EXACT-KEY-REGISTER.txt row(s) E14d. OI-487 EXACT-KEY end

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from km.claims.compare import scope_compatibility
from km.claims.identity import norm_key
from km.claims.scope_vote import (
    SCOPE_KEY_ALIASES,
    SCOPE_KEYS,
    VOTE_RULES,
    canonicalize_scope,
    eff_polarity,
    has_neg_token,
    same_pass_distinct_scopes,
    scope_blind_key,
)

_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

import oi144_ab_score as oi144  # noqa: E402
from score_run_gold import (  # noqa: E402
    FALLBACK_DATE_BAND_DAYS,
    FactView,
    claim_matches_fact,
)
from score_run_gold import (  # noqa: E402
    _attribute_names as gold_attribute_names,
)
from score_run_gold import (  # noqa: E402
    _entity_names as gold_entity_names,
)
from tension_counterfactual import match_keys  # noqa: E402

__all__ = [
    "fold_key",
    "canon_scope_of",
    "same_pass_distinct_scopes",
    "replay_vote",
    "offline_cells",
    "h3_census",
    "classify_pair_stratum",
    "gate_s1",
    "normalize_scope_token",
    "SliceWEquivalence",
    "build_slice_w_equivalence",
    "tolerant_scope",
    "classify_scope_match",
    "wrong_scope_gap_band",
    "slice_w_precision",
    "attestation_dissonance",
    "gate_s2",
    "gate_s3",
    "double_encode",
    "fold_effects",
    "zero_fp_check",
    "gate_p",
    "gate_j",
    "load_campaign_manifest",
    "group_runs_by_arm",
    "score",
    "write_scorecard",
    "main",
]

# --------------------------------------------------------------------------------------
# constants
# --------------------------------------------------------------------------------------

#: Default arm names as the D1 driver registry spells them.
DEFAULT_ARM_NAMES: dict[str, str] = {"A0": "v1", "A1": "v1.1", "A2": "v1.1-force"}

#: Plan §1 slice-H in-stratum PAIR denominators (top-13 cut; review round-3 finding 2).
#: The gate reports against the MANIFEST's pair list; these are the expected counts and a
#: mismatch is a loud warning, never a silent re-basis.
SLICE_H_EXPECTED_PAIRS: dict[str, int] = {"both_empty": 65, "asymmetric": 25, "both_nonempty": 5}

#: Plan §1 slice-W denominator (81 of 94 scoped gold facts; review round-3 finding 3).
SLICE_W_GOLD_DENOMINATOR = 81

#: OI-206 defect 1 — G-S2's wrong-scope arbitration is only meaningful over a NON-VACUOUS
#: slice-W gold basis. The published campaign scorecard read `PASS … wrong-scope 0.0` off a
#: 0/0: the gold join matched 0 facts of the expected 81 and nothing said so. Below either
#: floor the gate now reports PENDING with an explicit reason; it may never read PASS.
#: The denominator floor is a FRACTION of the plan expectation (a half-recovered join is
#: still not a measurement); the matched floor catches a healthy denominator with an empty
#: matcher, which is the same 0/0 one join later.
SLICE_W_MIN_DENOMINATOR_FRACTION = 0.5
SLICE_W_MIN_MATCHED_FACTS = 1

#: A0 runs ×3 replicates (plan D4) — the G-S3 noise floor is a property of REPLICATES.
EXPECTED_A0_REPLICATES = 3

#: The three known G-P exemplar tensions (design §3), called out for hand classification.
GP_EXEMPLAR_TENSIONS: tuple[str, ...] = ("3bbc52c5", "673ca893", "ebdfca71")

#: The factorial's offline factors.
VOTE_RULE_NAMES: tuple[str, ...] = ("majority", "prefer_non_empty")
FOLD_STATES: tuple[bool, ...] = (False, True)

#: Slices whose metrics gate G-S3 (slice W is synthetic gold — reported, never gated).
GATED_SLICES: tuple[str, ...] = ("H", "C")

_RUNAWAY_RE = re.compile(r"runaway|whitespace|unparseable", re.IGNORECASE)


def _mean(xs: Sequence[float]) -> float:
    return statistics.fmean(xs) if xs else 0.0


# --------------------------------------------------------------------------------------
# canonicalization + fold-aware identity
# --------------------------------------------------------------------------------------
def canon_scope_of(claim: Mapping, counters: dict | None = None) -> dict:
    """Uniformly canonicalized scope of one claim (ALL arms — finding 5)."""
    s = claim.get("scope")
    return canonicalize_scope(s if isinstance(s, dict) else {}, counters)


def fold_key(claim: Mapping, fold: bool = False) -> tuple:
    """``scope_blind_key`` with ``eff_polarity`` substituted for raw polarity when folding.

    The polarity element is the key's LAST component (``scope_vote.scope_blind_key``); the
    substitution — never a reimplementation — is how the fold enters the matcher key.
    """
    key = scope_blind_key(dict(claim))
    if not fold:
        return key
    return (*key[:-1], eff_polarity(str(claim.get("polarity")), claim.get("value_raw")))


def _weight(claim: Mapping) -> int:
    return max(1, len(claim.get("sighting_passes") or [1]))


# --------------------------------------------------------------------------------------
# offline vote replay (the 12 cells)
# --------------------------------------------------------------------------------------
def replay_vote(
    claims: Sequence[Mapping],
    rule: str,
    *,
    fold: bool = False,
    counters: dict | None = None,
) -> dict:
    """Replay the extract-side vote OFFLINE over converged records.

    Groups by :func:`fold_key`, canonicalizes every member's scope (uniformly, all arms),
    weights each member by its sighting count and dispatches ``VOTE_RULES[rule]`` — the
    same imported functions the shipped ``apply_scope_vote`` dispatches. Groups tripping
    the shipped H3 same-pass guard (:func:`same_pass_distinct_scopes` — the SAME imported
    predicate) are SKIPPED exactly as the shipped vote skips them: every member keeps its
    own canon scope, counted in ``groups_same_pass_skipped`` and excluded from the
    winner-based stats.

    Returns ``{"claims": [(claim, canon_scope, winner_scope), ...], "stats": {...}}``.
    """
    rule_fn = VOTE_RULES[rule]
    groups: dict[tuple, list[tuple[Mapping, dict]]] = defaultdict(list)
    for c in claims:
        groups[fold_key(c, fold)].append((c, canon_scope_of(c, counters)))

    out: list[tuple[Mapping, dict, dict]] = []
    stats = {
        "rule": rule,
        "fold": fold,
        "n_claims": len(claims),
        "n_groups": len(groups),
        "groups_same_pass_skipped": 0,
        "groups_scoped_winner": 0,
        "groups_with_scoped_member": 0,
        "scoped_winner_given_scoped_member": 0,
        "members_rewritten": 0,
    }
    for members in groups.values():
        if same_pass_distinct_scopes(
            (canon, c.get("sighting_passes") or []) for c, canon in members
        ):
            stats["groups_same_pass_skipped"] += 1
            for c, canon in members:
                out.append((c, canon, canon))
            continue
        winner = rule_fn([(canon, _weight(c)) for c, canon in members])
        has_scoped = any(canon for _, canon in members)
        if has_scoped:
            stats["groups_with_scoped_member"] += 1
        if winner:
            stats["groups_scoped_winner"] += 1
            if has_scoped:
                stats["scoped_winner_given_scoped_member"] += 1
        for c, canon in members:
            if winner != canon:
                stats["members_rewritten"] += 1
            out.append((c, canon, winner))
    stats["post_vote_scope_emission_rate"] = (
        sum(1 for _, _, w in out if w) / len(out) if out else 0.0
    )
    stats["scoped_winner_keep_rate"] = (
        stats["scoped_winner_given_scoped_member"] / stats["groups_with_scoped_member"]
        if stats["groups_with_scoped_member"]
        else 0.0
    )
    return {"claims": out, "stats": stats}


def _run_claims(run: oi144.Run, docs: Iterable[str] | None = None) -> list[dict]:
    docset = set(docs) if docs is not None else None
    return [c for d, cs in run.claims_by_doc.items() if docset is None or d in docset for c in cs]


def offline_cells(runs_by_arm: Mapping[str, Sequence[oi144.Run]]) -> list[dict]:
    """The 12 offline cells: 3 arms × vote rule {majority, prefer_non_empty} × fold {off,on}.

    Per cell: per-replicate replay stats + the replicate MEAN of the headline rates (A0's
    three replicates are the reason the values are lists).
    """
    cells = []
    for arm_label in ("A0", "A1", "A2"):
        runs = runs_by_arm.get(arm_label) or []
        for rule in VOTE_RULE_NAMES:
            for fold in FOLD_STATES:
                per_run = []
                for run in runs:
                    counters: dict = {}
                    rep = replay_vote(_run_claims(run), rule, fold=fold, counters=counters)
                    per_run.append({"run_tag": run.run_tag, **rep["stats"], **counters})
                cells.append(
                    {
                        "arm": arm_label,
                        "rule": rule,
                        "fold": fold,
                        "replicates": per_run,
                        "post_vote_scope_emission_rate_mean": _mean(
                            [r["post_vote_scope_emission_rate"] for r in per_run]
                        ),
                        "n_groups_mean": _mean([r["n_groups"] for r in per_run]),
                        "members_rewritten_mean": _mean([r["members_rewritten"] for r in per_run]),
                    }
                )
    return cells


# --------------------------------------------------------------------------------------
# H3 same-pass census (BLOCKS any flip)
# --------------------------------------------------------------------------------------
def h3_census(claims: Sequence[Mapping], counters: dict | None = None) -> dict:
    """Design §6 "Known loss class": ``scope_blind_key`` groups where ≥2 DISTINCT non-empty
    canonical scopes co-occur within ONE pass (``sighting_passes`` intersection) — the
    two-facts-not-jitter detector. The flag decision IS the shipped vote's guard predicate
    (:func:`same_pass_distinct_scopes`, imported — never a fork), so ``groups_flagged`` ==
    ``groups_guard_would_skip`` == the count of groups the shipped vote skips. Reported
    with the ``scope_none_stripped`` counter."""
    counters = counters if counters is not None else {}
    groups: dict[tuple, list[tuple[Mapping, dict]]] = defaultdict(list)
    for c in claims:
        groups[fold_key(c, False)].append((c, canon_scope_of(c, counters)))

    flagged = []
    for key, members in groups.items():
        if not same_pass_distinct_scopes(
            (canon, c.get("sighting_passes") or []) for c, canon in members
        ):
            continue
        # example detail (which passes / which scopes) for the flagged group only.
        by_pass: dict[Any, set[str]] = defaultdict(set)
        for c, canon in members:
            if not canon:
                continue
            blob = json.dumps(canon, sort_keys=True, ensure_ascii=False)
            for p in c.get("sighting_passes") or []:
                by_pass[p].add(blob)
        flagged.append(
            {
                "key": [str(k) for k in key],
                "passes": sorted(str(p) for p, scopes in by_pass.items() if len(scopes) >= 2),
                "distinct_scopes": sorted({s for ss in by_pass.values() for s in ss}),
                "n_members": len(members),
            }
        )
    return {
        "groups_flagged": len(flagged),
        "groups_guard_would_skip": len(flagged),
        "n_groups": len(groups),
        "examples": flagged[:20],
        "scope_none_stripped": int(counters.get("scope_none_stripped", 0)),
    }


# --------------------------------------------------------------------------------------
# G-S1 — stratified clearance
# --------------------------------------------------------------------------------------
def classify_pair_stratum(pair: Mapping) -> str:
    """Both-empty / asymmetric / both-nonempty from the pair's RAW pole scopes.

    RAW deliberately (module deviation 6, review finding 2b): the plan's 65/25/5
    denominators come from the design census over raw stored scopes; classifying the
    canonical scopes instead measures 72/18/5 (7 asymmetric poles drop their only key at
    canonicalization). The clearance MEASUREMENT keeps canonicalizing — only the
    denominator basis is raw."""
    a = pair.get("scope_a") or {}
    b = pair.get("scope_b") or {}
    if not a and not b:
        return "both_empty"
    if a and b:
        return "both_nonempty"
    return "asymmetric"


def _in_stratum_pairs(
    pairs: Sequence[Mapping], slice_h_docs: Iterable[str]
) -> tuple[list[Mapping], int, int]:
    """Filter to pairs whose BOTH poles' doc_ids sit inside the slice-H doc set (review
    finding 2a — the full-census 133-pair split must not deflate clearance). Pairs
    carrying no doc ids cannot be filtered: kept, counted loudly."""
    docset = set(slice_h_docs)
    kept: list[Mapping] = []
    out_of_stratum = no_doc_ids = 0
    for p in pairs:
        da, db = p.get("doc_a_id"), p.get("doc_b_id")
        if da is None and db is None:
            no_doc_ids += 1
            kept.append(p)
            continue
        if (da is None or str(da) in docset) and (db is None or str(db) in docset):
            kept.append(p)
        else:
            out_of_stratum += 1
    return kept, out_of_stratum, no_doc_ids


def _match_pole(pole: Mapping, arm_index: Mapping[Any, list[int]]) -> list[int]:
    """Indices of arm claims matching this pole under ``match_keys`` (imported)."""
    seen: list[int] = []
    for k in match_keys(dict(pole)):
        seen.extend(arm_index.get(k, ()))
    return sorted(set(seen))


def _clearance_for_run(
    pairs: Sequence[Mapping],
    strata: Sequence[str],
    baseline_claims: Mapping[str, Mapping],
    voted: Sequence[tuple[Mapping, dict, dict]],
) -> dict:
    """Per-run clearance: pair clears when the matched poles' POST-VOTE scopes are no longer
    ``comparable`` (deviation 1). Pairs with an unmatched/unknown pole are not-evaluable."""
    arm_index: dict[Any, list[int]] = defaultdict(list)
    for i, (c, _canon, _w) in enumerate(voted):
        for k in match_keys(dict(c)):
            arm_index[k].append(i)

    cleared: Counter = Counter()
    evaluable: Counter = Counter()
    not_evaluable: Counter = Counter()
    for pair, stratum in zip(pairs, strata, strict=True):
        pa = baseline_claims.get(str(pair.get("claim_a_id")))
        pb = baseline_claims.get(str(pair.get("claim_b_id")))
        if pa is None or pb is None:
            not_evaluable[stratum] += 1
            continue
        ia, ib = _match_pole(pa, arm_index), _match_pole(pb, arm_index)
        if not ia or not ib:
            not_evaluable[stratum] += 1
            continue
        # deterministic 1-to-many: the lexicographically-smallest winner scope per pole —
        # input order must never decide a clearance.
        sa = min((voted[i][2] for i in ia), key=lambda s: json.dumps(s, sort_keys=True))
        sb = min((voted[i][2] for i in ib), key=lambda s: json.dumps(s, sort_keys=True))
        evaluable[stratum] += 1
        if scope_compatibility(sa, sb) != "comparable":
            cleared[stratum] += 1
    return {
        "cleared": dict(cleared),
        "evaluable": dict(evaluable),
        "not_evaluable": dict(not_evaluable),
    }


def gate_s1(
    runs_by_arm: Mapping[str, Sequence[oi144.Run]],
    slice_h_pairs: Sequence[Mapping],
    slice_h_docs: Sequence[str],
    *,
    baseline_claims: Mapping[str, Mapping] | None = None,
) -> dict:
    """G-S1 stratified clearance — both-empty vs asymmetric SEPARATELY, per vote rule, with
    in-stratum PAIR denominators from the campaign manifest's slice-H pair list (65/25/5
    expected — a mismatch is a loud warning, never a silent re-basis). Supplied pairs are
    filtered to both-poles-in-stratum first (deviation 6)."""
    slice_h_pairs, out_of_stratum, no_doc_ids = _in_stratum_pairs(slice_h_pairs, slice_h_docs)
    strata = [classify_pair_stratum(p) for p in slice_h_pairs]
    denominators = dict(Counter(strata))
    warnings = []
    for stratum, expected in SLICE_H_EXPECTED_PAIRS.items():
        got = denominators.get(stratum, 0)
        if got != expected:
            warnings.append(
                f"slice-H {stratum} pair denominator {got} != plan-expected {expected} "
                "(reporting against the manifest's list, as specified)"
            )

    arms: dict[str, dict] = {}
    for arm_label in ("A1", "A2", "A0"):
        runs = runs_by_arm.get(arm_label) or []
        per_rule: dict[str, dict] = {}
        for rule in VOTE_RULE_NAMES:
            per_run = []
            for run in runs:
                rep = replay_vote(_run_claims(run, slice_h_docs), rule)
                p = rep["stats"]["post_vote_scope_emission_rate"]
                keep = rep["stats"]["scoped_winner_keep_rate"]
                entry: dict[str, Any] = {
                    "run_tag": run.run_tag,
                    "post_vote_scope_emission_rate": p,
                    # deviation 3 — UPPER BOUNDS from the arm's OWN behavior, consistent
                    # with the clearance primitive (empty-vs-scoped is 'comparable', so
                    # BOTH poles must end up scoped); excluded from verdict logic.
                    "predicted_clearance_upper_bound": {
                        "both_empty": p**2,
                        "asymmetric": keep * p,
                    },
                }
                if baseline_claims is not None:
                    entry["clearance"] = _clearance_for_run(
                        slice_h_pairs, strata, baseline_claims, rep["claims"]
                    )
                per_run.append(entry)
            per_rule[rule] = {
                "replicates": per_run,
                "predicted_clearance_upper_bound_mean": {
                    s: _mean([r["predicted_clearance_upper_bound"][s] for r in per_run])
                    for s in ("both_empty", "asymmetric")
                },
            }
            if baseline_claims is not None and per_run:
                per_rule[rule]["clearance_rate_mean"] = {
                    s: _mean(
                        [
                            (r["clearance"]["cleared"].get(s, 0) / denominators[s])
                            if denominators.get(s)
                            else 0.0
                            for r in per_run
                        ]
                    )
                    for s in ("both_empty", "asymmetric")
                }
        arms[arm_label] = per_rule

    verdict = "PENDING" if baseline_claims is None else "MEASURED"
    return {
        "verdict": verdict,
        "verdict_note": (
            "clearance needs --baseline-claims (live pole payloads); predictions + "
            "stratified denominators are computed — inputs listed, never a silent omission"
            if baseline_claims is None
            else "clearance measured against the manifest pair list (owner reads the table)"
        ),
        "denominators": denominators,
        "expected_denominators": dict(SLICE_H_EXPECTED_PAIRS),
        "out_of_stratum_pairs": out_of_stratum,
        "pairs_without_doc_ids": no_doc_ids,
        "stratum_basis": (
            "denominators classify RAW pole scopes (the plan census basis, deviation 6); "
            "clearance measurement canonicalizes"
        ),
        "warnings": warnings,
        "arms": arms,
        "clearance_primitive": (
            "pair clears when matched poles' post-vote canonical scopes read "
            "scope_compatibility != 'comparable' (module deviation 1)"
        ),
        "prediction_basis": (
            "predicted_clearance_upper_bound: both_empty = p², asymmetric = keep_rate × p "
            "(P(winners differ) not modeled — UPPER BOUNDS, excluded from verdict logic; "
            "module deviation 3)"
        ),
    }


# --------------------------------------------------------------------------------------
# OI-206 follow-up — the slice-W SCORING tolerance layer
#
# SCORER-SIDE ONLY. Nothing below is imported by, or mirrors, a production path: the G3
# canonicalizer (`km.claims.scope_vote.canonicalize_scope`) and the shipped vote are FROZEN
# and production scope semantics are a separate lever. This layer exists because the STRICT
# metric — `canonicalize_scope(emitted) == canonicalize_scope(gold)`, byte-strict values —
# measured the scorer's vocabulary coverage, not the arms: an adversarial audit of ALL 61
# "wrong" A1 rows of the 2026-08-08 campaign found ZERO genuinely-wrong conditions
# (D-IMPL-141 erratum). Three artifact classes drove it:
#
#   (a) VALUE language/spelling — the W renderer writes the condition in the document's own
#       language ("груз: замороженный") while gold carries the EN canonical token
#       ("cargo": "frozen"); likewise "on deck" vs "deck", "pull-down" vs "pulldown".
#   (b) KEY vocabulary — the renderer's LABELS (power/stowage/питание/укладка/груз/режим/
#       плечо) are not in the production alias map, so those keys are DROPPED at
#       canonicalization and the row reads `missing` (A0: 48 of 81) or the label leaks into
#       a generic key as a whole phrase ({"condition": "укладка: в трюме"}).
#   (c) CORRECT SUBSETS — an emitted proper subset of the gold conditions, all values right,
#       scored as `wrong`. It is its own class (`partial`), not a wrong condition.
#
# The tables are ENUMERATED FROM DATA — `worldspec["render"]["scope_phrases"]` is the exact
# generator that wrote the corpus, so every label/surface pair here is the one the documents
# actually contain. Nothing is guessed: a surface with no table entry stays UNEQUAL and is
# reported in `unmapped_value_tokens`.
# --------------------------------------------------------------------------------------

#: The W-world render labels → the gold scope key they label, enumerated from
#: `worldspec-w2.json`'s `render.scope_phrases` (both languages). Pinned statically so a
#: worldspec edit that changes the vocabulary breaks a test instead of silently re-basing
#: the metric; `build_slice_w_equivalence` re-derives it and the two are asserted equal.
#:
#: ⚠ `duty` → `mode` is a deliberate SELF-COLLISION resolution: `duty` is a member of the
#: frozen 24-key enum in its own right, AND it is the W renderer's English label for `mode`
#: ("duty: defrost" is literally printed where gold says mode=defrost). For SLICE-W SCORING
#: the two are treated as one key — the alternative (crediting `duty` only when the doc's own
#: rendering used the duty label) needs per-doc render provenance the scorer does not carry,
#: and every slice-W `duty` emission in the campaign traces to that label. This equivalence
#: is scoring-only and must NOT be read as a production alias.
#:
#: ⚠ **This table remains SCORING-ONLY — but it is no longer disjoint from production.** The
#: OI-207 Lever-A "A-small"/L1 build (session 34) landed **7 of these 10 rows** in the real
#: extract-side table `km.claims.scope_vote.SCOPE_KEY_ALIASES` (10 → 17 entries), dark:
#: `режим`→`mode`, `груз`→`cargo`, `плечо`→`leg`, `укладка`→`stow`, `stowage`→`stow`,
#: `power`→`plug`, `питание`→`plug`. The **3 rows that stay scoring-only** are:
#:   * `duty` → `mode` — the self-collision above; aliasing it would mean removing `duty`
#:     from the frozen enum, an owner call (analysis blocker B1). Production keeps the RU/EN
#:     W pair split (`режим`→`mode` vs a literal `duty`).
#:   * `leg` → `leg` and `cargo` → `cargo` — IDENTITY rows, needed only because this table is
#:     applied as a total map at scoring time. Both are enum keys, so production's
#:     `canonicalize_scope` already passes them through unchanged; they need no alias.
#: Keep the two tables reconciled by hand: this one is enumerated from the worldspec render
#: and is asserted equal to `build_slice_w_equivalence`; the production table is pinned by
#: `tests/unit/claims/test_scope_vote.py::test_alias_map_carries_the_oi207_lever_a_l1_seven`.
SLICE_W_RENDER_KEY_ALIASES: dict[str, str] = {
    "duty": "mode",
    "режим": "mode",
    "leg": "leg",
    "плечо": "leg",
    "stowage": "stow",
    "укладка": "stow",
    "power": "plug",
    "питание": "plug",
    "cargo": "cargo",
    "груз": "cargo",
}

#: Escape hatch for value surfaces the worldspec's own render table does not generate
#: (normalized surface → (gold key, gold value)). EMPTY on purpose: every surface the
#: campaign emitted is render-derived, and a hand-written entry here is a claim about the
#: corpus that the corpus does not make. Add one only WITH the row it explains.
SLICE_W_VALUE_EQUIVALENTS_EXTRA: dict[str, tuple[str, str]] = {}

#: z for the A2-vs-A1 wrong-scope band. The recorded campaign gap was 1.6pp at n≈80 where
#: the per-arm binomial SE alone is ~4.8pp — not evidence of anything. The A2>A1 FAIL now
#: requires the gap to clear `z ×` the SE of the DIFFERENCE.
A2_VS_A1_BAND_Z = 2.0

_TRAILING_PUNCT_RE = re.compile(r"[.,;:!?)\]]+$")
_DASHES = "-‐‑‒–—―"


def normalize_scope_token(value: Any) -> str:
    """Scoring-only surface normalization: NFKC, casefold, ``ё``→``е``, dashes→space,
    whitespace collapsed, trailing punctuation stripped. Interior words are never dropped
    (no stop-word heuristic — preposition handling is table-driven, see the module note)."""
    s = unicodedata.normalize("NFKC", str(value)).casefold().replace("ё", "е")
    for dash in _DASHES:
        s = s.replace(dash, " ")
    s = _TRAILING_PUNCT_RE.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


@dataclass(frozen=True)
class SliceWEquivalence:
    """The three scoring tables derived from one worldspec's render section.

    * ``key_aliases``   normalized render LABEL → gold scope key
    * ``value_map``     normalized value SURFACE → (gold key, gold value)
    * ``phrase_map``    normalized full rendered phrase ("укладка: в трюме") → (key, value)
    """

    key_aliases: Mapping[str, str]
    value_map: Mapping[str, tuple[str, str]]
    phrase_map: Mapping[str, tuple[str, str]]


def build_slice_w_equivalence(worldspec: Mapping) -> SliceWEquivalence:
    """Enumerate the slice-W scoring tables from ``render.scope_phrases``.

    Loud on ambiguity: if one value surface would map to two different (key, value) pairs
    the key-repair below could invent a condition, so the build RAISES rather than pick.
    A worldspec with no render section yields empty tables — the tolerant stratum then
    degenerates to the strict one (modulo surface normalization), which is the safe
    direction.
    """
    key_aliases: dict[str, str] = {}
    value_map: dict[str, tuple[str, str]] = {}
    phrase_map: dict[str, tuple[str, str]] = {}

    def _record(surface: str, pair: tuple[str, str]) -> None:
        norm = normalize_scope_token(surface)
        if not norm:
            return
        prior = value_map.get(norm)
        if prior is not None and prior != pair:
            raise ValueError(
                f"ambiguous slice-W value surface {norm!r}: maps to both {prior} and {pair} "
                "— the scoring value map must be a function"
            )
        value_map[norm] = pair

    for phrase in (worldspec.get("render") or {}).get("scope_phrases") or []:
        pair = (str(phrase["key"]), str(phrase["value"]))
        _record(pair[1], pair)
        for lang in ("en", "ru"):
            rendered = phrase.get(lang)
            if not rendered:
                continue
            label, sep, surface = str(rendered).partition(":")
            if not sep:
                continue
            key_aliases[normalize_scope_token(label)] = pair[0]
            _record(surface, pair)
            phrase_map[normalize_scope_token(rendered)] = pair

    for surface, pair in SLICE_W_VALUE_EQUIVALENTS_EXTRA.items():
        _record(surface, pair)

    return SliceWEquivalence(
        key_aliases=dict(key_aliases), value_map=dict(value_map), phrase_map=dict(phrase_map)
    )


def tolerant_scope(
    raw_scope: Mapping | None,
    equivalence: SliceWEquivalence,
    *,
    counters: dict | None = None,
    unmapped: list | None = None,
) -> dict:
    """The scoring-tolerant canonical form of ONE raw scope dict (slice-W only).

    Operates on the RAW scope, never on ``canonicalize_scope`` output: the render labels the
    layer exists to recognise are exactly the keys production DROPS. Per entry, in order:

    1. the ``none`` sentinel and null values carry no condition and are stripped (same
       semantics as the production canonicalizer);
    2. a value that is a rendered PHRASE — or a ``;``-separated list of them, which is how
       the model stuffs conditions into a generic key — decomposes into its (key, value)
       pairs;
    3. the key is mapped through ``key_aliases`` (render label → gold key);
    4. the value is mapped through ``value_map`` (RU/EN surface → gold token). If the value
       is an unambiguous W vocabulary surface belonging to a DIFFERENT key, the key is
       repaired from it and the repair is counted (``slice_w_key_repaired_by_value``) — safe
       here only because the build asserts each surface belongs to exactly one key, so the
       repair cannot manufacture a condition the emission did not state;
    5. anything unmapped keeps its normalized surface — it will NOT compare equal to a gold
       token — and is appended to ``unmapped``.

    A collision where two entries write DIFFERENT values to one target key is a CONFLICT
    (review finding 1, 2026-08-08): silently keeping the first writer could launder an
    explicitly wrong emitted value behind a key-repair (e.g. ``{"cargo": "оттайка",
    "mode": "transit"}`` vs gold ``{"mode": "defrost"}`` — the repair writes
    ``mode=defrost`` and would mask the emission's own ``mode=transit``). A conflicted
    scope gains the reserved ``__conflict__`` marker — a key no gold fact carries — so
    ``classify_scope_match`` reads it ``wrong``, and ``slice_w_scope_conflict`` counts it.
    Same-value double-writes stay benign (idempotent).
    """
    out: dict = {}

    def _bump(name: str) -> None:
        if counters is not None:
            counters[name] = counters.get(name, 0) + 1

    def _put(target_key: str, target_value: str) -> None:
        existing = out.get(target_key)
        if existing is not None and existing != target_value:
            out["__conflict__"] = "true"
            _bump("slice_w_scope_conflict")
            return
        out[target_key] = target_value

    for raw_key in sorted(raw_scope or {}, key=str):
        value = (raw_scope or {})[raw_key]
        if value is None:
            continue
        key = normalize_scope_token(raw_key)
        norm_value = normalize_scope_token(value)
        if key == "none" or norm_value in ("", "none"):
            continue

        segments = [s.strip() for s in re.split(r"[;\n]", norm_value) if s.strip()]
        if segments and all(s in equivalence.phrase_map for s in segments):
            for segment in segments:
                seg_key, seg_value = equivalence.phrase_map[segment]
                _put(seg_key, seg_value)
            _bump("slice_w_phrase_decomposed")
            continue

        mapped = equivalence.value_map.get(norm_value)
        if mapped is None:
            if unmapped is not None:
                unmapped.append((key, norm_value))
            _bump("slice_w_value_unmapped")
            _put(equivalence.key_aliases.get(key, key), norm_value)
            continue

        value_key, gold_value = mapped
        aliased = equivalence.key_aliases.get(key, key)
        if aliased != value_key:
            _bump("slice_w_key_repaired_by_value")
        _put(value_key, gold_value)
    return out


def classify_scope_match(emitted: Mapping, gold: Mapping) -> str:
    """``correct`` | ``missing`` | ``partial`` | ``wrong`` for one matched gold fact.

    ``partial`` (a nonempty PROPER SUBSET of the gold conditions, every shared value right)
    is its own class: an under-stated scope is not a wrong scope. Over-scoping (a superset,
    or extra keys alongside right ones) stays ``wrong`` — it asserts a condition the gold
    does not.
    """
    if dict(emitted) == dict(gold):
        return "correct"
    if not emitted:
        return "missing"
    if set(emitted) < set(gold) and all(gold[k] == v for k, v in emitted.items()):
        return "partial"
    return "wrong"


def wrong_scope_gap_band(
    a1_wrong: int, a1_n: int, a2_wrong: int, a2_n: int, *, z: float = A2_VS_A1_BAND_Z
) -> dict:
    """One-sided binomial band on ``A2 − A1`` wrong-scope rates.

    The A2>A1 rule used a bare ``>``: the recorded campaign's 1.6pp gap at n≈80 "failed"
    against a per-arm SE of ~4.8pp. The SE of the DIFFERENCE uses the Agresti–Caffo
    adjustment (one pseudo-success + one pseudo-failure per arm) so a degenerate 0/1-vs-1/1
    comparison still has a finite band instead of a zero one that fails on any gap at all.
    """
    if a1_n <= 0 or a2_n <= 0:
        return {
            "a1_rate": 0.0,
            "a2_rate": 0.0,
            "gap": 0.0,
            "se": 0.0,
            "band": 0.0,
            "z": z,
            "exceeds_band": False,
            "basis": "empty denominator — not evaluated",
        }
    p1, p2 = a1_wrong / a1_n, a2_wrong / a2_n
    t1, t2 = (a1_wrong + 1) / (a1_n + 2), (a2_wrong + 1) / (a2_n + 2)
    se = math.sqrt(t1 * (1 - t1) / (a1_n + 2) + t2 * (1 - t2) / (a2_n + 2))
    gap = p2 - p1
    band = z * se
    return {
        "a1_rate": p1,
        "a2_rate": p2,
        "gap": gap,
        "se": se,
        "band": band,
        "z": z,
        "exceeds_band": gap > band,
        "basis": f"Agresti-Caffo SE of the difference, one-sided at z={z}",
    }


# --------------------------------------------------------------------------------------
# G-S2 — confidently-wrong detector
# --------------------------------------------------------------------------------------
def _slice_w_fact_views(worldspec: Mapping, slice_w_basenames: set[str]) -> dict[str, list]:
    """Scoped gold facts covered by slice W, as ``{fact_id: [FactView, ...]}`` (fact-level
    denominator — plan counting rule: facts whose ``docs[]`` include any slice-W path)."""
    entities = {e["id"]: e for e in worldspec.get("entities", [])}
    attributes = {a["name"]: a for a in worldspec.get("attributes", [])}
    out: dict[str, list] = {}
    for fact in worldspec.get("facts", []):
        if not fact.get("scope"):
            continue
        docs = [d for d in (fact.get("docs") or []) if Path(d).name in slice_w_basenames]
        if not docs:
            continue
        entity = entities.get(fact.get("entity"), {})
        attr = attributes.get(fact.get("attribute"), {})
        views = [
            FactView(
                fact_id=fact["id"],
                doc=doc,
                entity_names=gold_entity_names(entity),
                attribute_names=gold_attribute_names(attr),
                value_type=attr.get("value_type") or "text",
                value_norm=fact.get("value_norm"),
                value_raw=fact.get("value_raw") or "",
                modality=fact.get("modality") or "assert",
                polarity=fact.get("polarity") or "affirms",
                tolerance=attr.get("tolerance") or {},
                language=fact.get("language") or "und",
                source_type="other",
            )
            for doc in docs
        ]
        out[fact["id"]] = views
    return out


def _gold_scope_by_fact(worldspec: Mapping) -> dict[str, dict]:
    return {f["id"]: dict(f.get("scope") or {}) for f in worldspec.get("facts", [])}


def _alias_keys_used(raw_scope: Mapping, canon: Mapping) -> list[str]:
    used = []
    for raw_key in raw_scope:
        k = str(raw_key).strip().casefold()
        if k in SCOPE_KEY_ALIASES and SCOPE_KEY_ALIASES[k] in canon:
            used.append(k)
    return sorted(used)


def slice_w_precision(
    claims: Sequence[Mapping],
    worldspec: Mapping,
    slice_w_basenames: set[str],
    *,
    date_band_days: int = FALLBACK_DATE_BAND_DAYS,
) -> dict:
    """Slice-W scope precision vs W2 gold, in TWO strata (OI-206 follow-up).

    * **strict** — through ``canonicalize_scope``, byte-strict values: the metric of record,
      kept visible and unchanged in meaning.
    * **tolerant** — through :func:`tolerant_scope`: RU/EN value equivalence, the W render
      labels aliased onto the gold keys, rendered phrases decomposed. This is the
      DECISION-GRADE stratum (the strict one is artifact-dominated — see the module note).

    ``partial`` (a correct proper subset of the gold conditions) is its own class in BOTH
    strata; it was previously counted as ``wrong``. Alias credit, gold-alias flagging and
    the ``none``-scores-as-``{}`` rule are unchanged; the legacy top-level keys keep
    reporting the STRICT stratum.
    """
    fact_views = _slice_w_fact_views(worldspec, slice_w_basenames)
    gold_scopes = _gold_scope_by_fact(worldspec)
    equivalence = build_slice_w_equivalence(worldspec)

    gold_alias_hits = []
    canon_gold: dict[str, dict] = {}
    tolerant_gold: dict[str, dict] = {}
    for fid in fact_views:
        raw = gold_scopes.get(fid, {})
        canon = canonicalize_scope(raw)
        canon_gold[fid] = canon
        tolerant_gold[fid] = tolerant_scope(raw, equivalence)
        raw_norm = {str(k).strip().casefold(): str(v) for k, v in raw.items()}
        if canon != raw_norm:
            gold_alias_hits.append({"fact_id": fid, "gold": raw, "canonical": canon})

    matched = alias_credit = 0
    strict_counts: Counter = Counter()
    tolerant_counts: Counter = Counter()
    tolerant_counters: dict = {}
    unmapped: list = []
    wrong_examples: list[dict] = []
    tolerant_wrong_examples: list[dict] = []
    for fid, views in fact_views.items():
        hit = None
        for c in claims:
            if any(claim_matches_fact(dict(c), v, date_band_days=date_band_days) for v in views):
                hit = c
                break
        if hit is None:
            continue
        matched += 1
        raw_scope = hit.get("scope") if isinstance(hit.get("scope"), dict) else {}
        canon = canonicalize_scope(raw_scope)  # `none` strips here → scores as {}
        if _alias_keys_used(raw_scope or {}, canon):
            alias_credit += 1

        strict_cls = classify_scope_match(canon, canon_gold[fid])
        strict_counts[strict_cls] += 1
        if strict_cls == "wrong" and len(wrong_examples) < 15:
            wrong_examples.append({"fact_id": fid, "gold": canon_gold[fid], "emitted": canon})

        tol = tolerant_scope(raw_scope, equivalence, counters=tolerant_counters, unmapped=unmapped)
        tolerant_cls = classify_scope_match(tol, tolerant_gold[fid])
        tolerant_counts[tolerant_cls] += 1
        if tolerant_cls == "wrong" and len(tolerant_wrong_examples) < 15:
            tolerant_wrong_examples.append(
                {
                    "fact_id": fid,
                    "gold": tolerant_gold[fid],
                    "emitted": tol,
                    "raw_scope": raw_scope,
                }
            )

    def _stratum(counts: Counter) -> dict:
        return {
            "correct": counts["correct"],
            "wrong": counts["wrong"],
            "missing": counts["missing"],
            "partial": counts["partial"],
            "scope_precision": (counts["correct"] / matched) if matched else 0.0,
            "wrong_scope_rate": (counts["wrong"] / matched) if matched else 0.0,
        }

    strict = _stratum(strict_counts)
    tolerant = {
        **_stratum(tolerant_counts),
        "wrong_examples": tolerant_wrong_examples,
        "unmapped_value_tokens": sorted({f"{k}={v}" for k, v in unmapped}),
        "counters": dict(tolerant_counters),
    }
    denominator = len(fact_views)
    return {
        "denominator": denominator,
        "expected_denominator": SLICE_W_GOLD_DENOMINATOR,
        "denominator_matches_plan": denominator == SLICE_W_GOLD_DENOMINATOR,
        "matched_facts": matched,
        # legacy top-level keys = the STRICT stratum (kept for the record; `partial` no
        # longer counts as `wrong` in either stratum — OI-206 follow-up class (c)).
        "scope_correct": strict["correct"],
        "scope_precision": strict["scope_precision"],
        "wrong_scope": strict["wrong"],
        "wrong_scope_rate": strict["wrong_scope_rate"],
        "missing_scope": strict["missing"],
        "partial_scope": strict["partial"],
        "strict": strict,
        "tolerant": tolerant,
        "alias_credit_claims": alias_credit,
        "gold_alias_hits": gold_alias_hits,
        "gold_alias_hits_flagged": bool(gold_alias_hits),
        "wrong_examples": wrong_examples,
    }


def _collapse_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s).casefold()


def attestation_dissonance(
    claims: Sequence[Mapping],
    text_of_chunk: Callable[[Any], str | None],
    *,
    degraded_basis: bool = False,
) -> dict:
    """Model-free chunk-attestation (design rule-4 derivability): every canonical scope
    VALUE must appear in the chunk text or section path; a scoped claim carrying any
    unattested value is dissonant."""
    scoped = dissonant = 0
    examples = []
    for c in claims:
        canon = canon_scope_of(c)
        if not canon:
            continue
        scoped += 1
        text = text_of_chunk(c.get("chunk_id"))
        hay = _collapse_ws(text) if text else ""
        missing = [
            f"{k}={v}" for k, v in canon.items() if not hay or _collapse_ws(str(v)) not in hay
        ]
        if missing:
            dissonant += 1
            if len(examples) < 15:
                examples.append({"chunk_id": c.get("chunk_id"), "unattested": missing})
    return {
        "scoped_claims": scoped,
        "dissonant_claims": dissonant,
        "dissonance_rate": (dissonant / scoped) if scoped else 0.0,
        "degraded_basis": degraded_basis,
        "examples": examples,
    }


def gate_s2(
    runs_by_arm: Mapping[str, Sequence[oi144.Run]],
    worldspec: Mapping,
    slice_docs: Mapping[str, list[str]],
    slice_w_basenames: set[str],
    *,
    chunk_texts: Mapping[str, str] | None = None,
) -> dict:
    """G-S2 — slice-W gold precision + H+C attestation dissonance + A2-vs-A1 wrong-scope +
    the vote-rule arbitration."""
    per_arm: dict[str, dict] = {}
    hc_docs = list(slice_docs.get("H", [])) + list(slice_docs.get("C", []))
    for arm_label in ("A0", "A1", "A2"):
        runs = runs_by_arm.get(arm_label) or []
        w_claims = [c for run in runs for c in _run_claims(run, slice_docs.get("W", []))]
        precision = slice_w_precision(w_claims, worldspec, slice_w_basenames)

        hc_claims = [c for run in runs for c in _run_claims(run, hc_docs)]
        if chunk_texts is not None:
            texts: Mapping[str, str] = chunk_texts
            degraded = False
        else:
            # fallback basis: the union of converged quotes per chunk (flagged degraded).
            quote_union: dict[str, list[str]] = defaultdict(list)
            for c in hc_claims:
                if c.get("quote"):
                    quote_union[str(c.get("chunk_id"))].append(str(c["quote"]))
            texts = {k: " \n ".join(v) for k, v in quote_union.items()}
            degraded = True

        def _lookup(cid: Any, _texts: Mapping[str, str] = texts) -> str | None:
            return _texts.get(str(cid))

        attest = attestation_dissonance(hc_claims, _lookup, degraded_basis=degraded)

        # per vote rule wrong-scope arbitration input: post-vote dissonance on H+C
        per_rule = {}
        for rule in VOTE_RULE_NAMES:
            rep = replay_vote(hc_claims, rule)
            post = [{**dict(c), "scope": winner} for c, _canon, winner in rep["claims"]]
            per_rule[rule] = attestation_dissonance(post, _lookup, degraded_basis=degraded)
        per_arm[arm_label] = {
            "slice_w": precision,
            "attestation_h_c": attest,
            "attestation_by_vote_rule": per_rule,
        }

    a1 = per_arm.get("A1", {}).get("slice_w", {})
    a2 = per_arm.get("A2", {}).get("slice_w", {})
    # OI-206 follow-up: the arbitration reads the TOLERANT stratum (the strict one measures
    # scorer vocabulary coverage, not the arms) and the A2>A1 FAIL must clear a binomial
    # band — the recorded 1.6pp gap at n≈80 was inside the noise.
    band = wrong_scope_gap_band(
        int(a1.get("tolerant", {}).get("wrong", 0)),
        int(a1.get("matched_facts", 0)),
        int(a2.get("tolerant", {}).get("wrong", 0)),
        int(a2.get("matched_facts", 0)),
    )
    a2_fails = bool(a1) and bool(a2) and band["exceeds_band"]

    # vote-rule arbitration: the rule with the lower mean post-vote dissonance across A1/A2
    # wins; a tie keeps majority (the conservative census reading).
    rule_scores = {}
    for rule in VOTE_RULE_NAMES:
        vals = [
            per_arm[a]["attestation_by_vote_rule"][rule]["dissonance_rate"]
            for a in ("A1", "A2")
            if per_arm.get(a)
        ]
        rule_scores[rule] = _mean(vals)
    arbitrated = (
        "prefer_non_empty"
        if rule_scores.get("prefer_non_empty", 0.0) < rule_scores.get("majority", 0.0)
        else "majority"
    )

    failures = []
    if a2_fails:
        failures.append(
            f"A2 tolerant wrong-scope rate {band['a2_rate']:.4f} exceeds A1's "
            f"{band['a1_rate']:.4f} by {band['gap']:.4f} > band {band['band']:.4f} "
            "(forced emission manufactures wrong scopes)"
        )

    # OI-206 defect 1: a vacuous slice-W basis can never read PASS. Both arbitration arms
    # are checked — a 0/0 wrong-scope rate on either side makes the comparison meaningless.
    min_denominator = max(
        SLICE_W_MIN_MATCHED_FACTS,
        int(SLICE_W_MIN_DENOMINATOR_FRACTION * SLICE_W_GOLD_DENOMINATOR),
    )
    pending_reasons: list[str] = []
    for label in ("A1", "A2"):
        sw = per_arm[label]["slice_w"]
        if sw["denominator"] < min_denominator:
            pending_reasons.append(
                f"{label}: slice-W gold denominator {sw['denominator']} is below the floor "
                f"{min_denominator} (plan-expected {sw['expected_denominator']}) — the "
                "wrong-scope rate is vacuous, NOT a pass"
            )
        elif sw["matched_facts"] < SLICE_W_MIN_MATCHED_FACTS:
            pending_reasons.append(
                f"{label}: 0 of {sw['denominator']} slice-W gold facts matched any arm claim "
                "— wrong_scope_rate is a 0/0, NOT a pass"
            )

    if failures:
        verdict = "FAIL"
    elif pending_reasons:
        verdict = "PENDING"
    else:
        verdict = "PASS"
    return {
        "verdict": verdict,
        "failures": failures,
        "pending_reasons": pending_reasons,
        "slice_w_min_denominator": min_denominator,
        "verdict_note": (
            "slice-W gold basis vacuous — the wrong-scope arbitration is NOT evaluated; "
            "the attestation-dissonance and vote-rule rows below are still measured "
            "(OI-206 defect 1)"
            if pending_reasons and not failures
            else "wrong-scope arbitration evaluated over a non-vacuous slice-W gold basis"
        ),
        "arms": per_arm,
        "a2_vs_a1_wrong_scope": {
            # `a1`/`a2` stay the STRICT rates (the metric of record); the decision reads the
            # tolerant pair against the binomial band (OI-206 follow-up).
            "a1": a1.get("wrong_scope_rate"),
            "a2": a2.get("wrong_scope_rate"),
            "a1_tolerant": a1.get("tolerant", {}).get("wrong_scope_rate"),
            "a2_tolerant": a2.get("tolerant", {}).get("wrong_scope_rate"),
            "band": band,
            "basis": "tolerant",
            "a2_fails": a2_fails,
        },
        "vote_rule_arbitration": {
            "dissonance_by_rule": rule_scores,
            "arbitrated_rule": arbitrated,
            "tie_break": "majority (conservative)",
        },
    }


# --------------------------------------------------------------------------------------
# G-S3 — regression (gate_g4 reused verbatim against A0's replicate noise floor)
# --------------------------------------------------------------------------------------
def gate_s3(
    runs_by_arm: Mapping[str, Sequence[oi144.Run]],
    slice_docs: Mapping[str, list[str]],
    arm_label: str,
    *,
    gost_gold: Mapping | None = None,
) -> dict:
    """G-S3 for ONE arm (A1 or A2): REUSE ``oi144.gate_g4`` — two-sided bands on
    json_validity / citation_fail_rate / claims_per_chunk / truncation / salvage, absolute
    floors, optional GOST gold band. The "v1" series is A0's THREE replicates (plan D4:
    the noise floor is a property of replicates; the arm is a single run compared against
    A0's replicate-derived band). Vocabulary compliance uses the 24-key ``SCOPE_KEYS``
    (via ``vocabulary_compliance``'s ``standard`` parameter — oi144's own default stays)."""
    a0_runs = list(runs_by_arm.get("A0") or [])
    arm_runs = list(runs_by_arm.get(arm_label) or [])
    series: dict[str, dict[str, dict[str, list[float]]]] = {}
    for slice_name, docs in slice_docs.items():
        metrics: dict[str, dict[str, list[float]]] = {
            m: {"v1": [], "arm": []} for m in oi144.GUARD_METRICS
        }
        for run in a0_runs:
            stats = oi144._guard_stats(run, docs)
            for m in oi144.GUARD_METRICS:
                metrics[m]["v1"].append(float(stats[m]))
        for run in arm_runs:
            stats = oi144._guard_stats(run, docs)
            for m in oi144.GUARD_METRICS:
                metrics[m]["arm"].append(float(stats[m]))
        series[slice_name] = metrics

    per_doc_floors: dict[str, dict[str, dict[str, float]]] = {}
    all_docs = [d for docs in slice_docs.values() for d in docs]
    for doc in all_docs:
        v1_vals = [oi144._guard_stats(r, [doc]) for r in a0_runs]
        arm_vals = [oi144._guard_stats(r, [doc]) for r in arm_runs]
        per_doc_floors[doc] = {
            "v1": {
                m: _mean([float(s[m]) for s in v1_vals])
                for m in ("json_validity", "citation_fail_rate")
                if v1_vals
            },
            "arm": {
                m: _mean([float(s[m]) for s in arm_vals])
                for m in ("json_validity", "citation_fail_rate")
                if arm_vals
            },
        }

    g4 = oi144.gate_g4(series, per_doc_floors, gost_gold, gated_tiers=GATED_SLICES)
    vocab = {
        label: oi144.vocabulary_compliance(
            [c for r in runs_by_arm.get(label) or [] for c in _run_claims(r)],
            standard=SCOPE_KEYS,
        )
        for label in ("A0", arm_label)
    }
    g4["vocabulary_compliance_scope_keys_24"] = vocab
    g4["noise_floor_basis"] = (
        f"v1 series = A0 ×{len(a0_runs)} replicates; arm = {arm_label} single run "
        "(plan D4 — per-doc dispersion is NOT a substitute for run-to-run noise)"
    )
    if len(a0_runs) != EXPECTED_A0_REPLICATES:
        g4["failures"] = list(g4.get("failures", [])) + [
            f"A0 replicate count {len(a0_runs)} != {EXPECTED_A0_REPLICATES}: the noise floor "
            "degenerates toward the ε floor with unmeasured run-to-run noise"
        ]
        g4["verdict"] = "FAIL"
    return g4


# --------------------------------------------------------------------------------------
# G-P — polarity
# --------------------------------------------------------------------------------------
def double_encode(claims: Sequence[Mapping]) -> dict:
    """Per-arm double-encode rate: ``polarity == 'negates' AND has_neg_token(value_raw)``."""
    negates = [c for c in claims if c.get("polarity") == "negates"]
    double = [c for c in negates if has_neg_token(c.get("value_raw"))]
    return {
        "n_claims": len(claims),
        "n_negates": len(negates),
        "n_double_encoded": len(double),
        "rate_of_claims": (len(double) / len(claims)) if claims else 0.0,
        "rate_of_negates": (len(double) / len(negates)) if negates else 0.0,
    }


def fold_effects(claims: Sequence[Mapping]) -> dict:
    """Fold-on cluster-delta + tension-flip evaluation over the arm's collision groups.

    * merged groups: fold-on keys joining ≥2 distinct fold-off keys (opposite-polarity
      merges are the suppressed-contrast candidates — the exemplar class);
    * split groups: fold-off keys whose members disagree on ``eff_polarity`` (the design's
      "fold SPLITS mixed clusters" class — each split is a candidate NEW tension and goes
      to the hand-classification list).
    """
    off_to_on: dict[tuple, set[tuple]] = defaultdict(set)
    on_to_off: dict[tuple, set[tuple]] = defaultdict(set)
    off_polarities: dict[tuple, set[str]] = defaultdict(set)
    for c in claims:
        k_off, k_on = fold_key(c, False), fold_key(c, True)
        off_to_on[k_off].add(k_on)
        on_to_off[k_on].add(k_off)
        off_polarities[k_off].add(str(c.get("polarity")))

    merged = [
        {
            "fold_on_key": [str(x) for x in k_on],
            "n_source_groups": len(offs),
            "opposite_polarity": len({k[-1] for k in offs}) > 1,
        }
        for k_on, offs in on_to_off.items()
        if len(offs) >= 2
    ]
    split = [
        {"fold_off_key": [str(x) for x in k_off], "n_target_groups": len(ons)}
        for k_off, ons in off_to_on.items()
        if len(ons) >= 2
    ]
    return {
        "groups_fold_off": len(off_to_on),
        "groups_fold_on": len(on_to_off),
        "cluster_delta": len(off_to_on) - len(on_to_off),
        "merged_groups": len(merged),
        "merged_opposite_polarity": sum(1 for m in merged if m["opposite_polarity"]),
        "split_groups": len(split),
        "merged_examples": merged[:15],
        "split_examples": split[:15],
        "tension_flip_note": (
            "opposite-polarity merges = suppressed-contrast candidates; splits = candidate "
            "NEW tensions — both lists go to hand classification (design §3 G2)"
        ),
    }


def _pair_norm_key(c: Mapping, *, fold: bool) -> str | None:
    """The SHIPPED cluster identity for one gold pole — ``km.claims.identity.norm_key``
    (surface-free; the three fold-carrying identity keys are norm_key-shaped, design §3
    C2). Gold pairs carry no tolerance → ``None`` (norm_key's own default bucketing)."""
    return norm_key(
        str(c.get("value_type") or ""),
        c.get("value_norm"),
        None,
        str(c.get("modality") or ""),
        str(c.get("polarity") or ""),
        value_raw=str(c.get("value_raw") or ""),
        fold=fold,
    )


def zero_fp_check(gold_pairs: Sequence[Mapping]) -> dict:
    """G-P 0-FP hook vs the T-G1 contradiction gold (module deviation 4, review finding 1):
    a gold pair with a REAL expected tension whose poles MERGE under the fold —
    ``norm_key(fold=True)`` equal while ``norm_key(fold=False)`` unequal — is a suppressed
    contradiction = false positive. Verdict PASS iff zero. BLOCKS any fold flip.

    ``norm_key`` is the PRIMARY basis because it is what the fold actually ships in and it
    is surface-free (cross-language pairs evaluable); the old ``scope_blind_key`` basis
    keys on entity surface — vacuous cross-language — and survives only as the
    ``sbk_secondary`` report row. Text pairs (``norm_key`` → ``None``) are counted
    not-evaluable, never silently safe."""
    fp = []
    benign_merges = 0
    n_tension = 0
    evaluable = not_evaluable = 0
    sbk_fp = 0
    for pair in gold_pairs:
        a = (pair.get("a") or {}).get("claim") or {}
        b = (pair.get("b") or {}).get("claim") or {}
        if not a or not b:
            continue
        expected = pair.get("expected")
        is_tension = expected not in (None, "none")
        if is_tension:
            n_tension += 1

        # secondary (old) basis: scope_blind_key — reported, never gating
        sbk_merges = fold_key(a, True) == fold_key(b, True) and fold_key(a, False) != fold_key(
            b, False
        )
        if sbk_merges and is_tension:
            sbk_fp += 1

        ka_on, kb_on = _pair_norm_key(a, fold=True), _pair_norm_key(b, fold=True)
        if ka_on is None or kb_on is None:
            not_evaluable += 1
            continue
        evaluable += 1
        ka_off, kb_off = _pair_norm_key(a, fold=False), _pair_norm_key(b, fold=False)
        fold_merges = ka_on == kb_on and ka_off != kb_off
        if is_tension:
            if fold_merges:
                fp.append({"id": pair.get("id"), "expected": expected})
        elif fold_merges:
            benign_merges += 1
    return {
        "verdict": "PASS" if not fp else "FAIL",
        "gold_tension_pairs": n_tension,
        "false_positives": fp,
        "fp_count": len(fp),
        "evaluable_pairs": evaluable,
        "not_evaluable_pairs": not_evaluable,
        "benign_merges_on_none_pairs": benign_merges,
        "sbk_secondary": {
            "fp_count": sbk_fp,
            "note": (
                "scope_blind_key basis — surface-keyed, vacuous on cross-language pairs; "
                "REPORT ONLY (review finding 1)"
            ),
        },
        "basis": (
            "identity-level: the shipped norm_key(fold=True) equality (fold-off unequal) "
            "suppressing a gold-true pair; full contradict-engine replay deliberately not "
            "duplicated (deviation 4)"
        ),
    }


def gate_p(
    runs_by_arm: Mapping[str, Sequence[oi144.Run]],
    gold_pairs: Sequence[Mapping] | None,
    *,
    exemplar_classification: Mapping | None = None,
) -> dict:
    per_arm = {}
    for arm_label in ("A0", "A1", "A2"):
        claims = [c for r in runs_by_arm.get(arm_label) or [] for c in _run_claims(r)]
        per_arm[arm_label] = {
            "double_encode": double_encode(claims),
            "fold_effects": fold_effects(claims),
        }
    zero_fp = (
        zero_fp_check(gold_pairs)
        if gold_pairs is not None
        else {
            "verdict": "PENDING",
            "note": (
                "T-G1 contradiction gold not supplied (--contradiction-gold); comparison "
                "inputs are the per-arm fold_effects tables above. TODO: wire the gold file "
                "— never a silent omission"
            ),
        }
    )
    exemplars = {
        "tension_ids": list(GP_EXEMPLAR_TENSIONS),
        "status": "HAND-CLASSIFIED" if exemplar_classification else "PENDING-HAND-CLASSIFICATION",
        "classification": dict(exemplar_classification or {}),
        "note": (
            "the three known boolean double-encoded exemplars (design §3) — live-corpus "
            "tensions, classified by hand alongside every split-created candidate"
        ),
    }
    failures = list(zero_fp.get("failures", []))
    if zero_fp.get("verdict") == "FAIL":
        failures.append(f"fold suppresses {zero_fp['fp_count']} gold-true contradiction pair(s)")
    return {
        "verdict": zero_fp.get("verdict", "PENDING") if not failures else "FAIL",
        "failures": failures,
        "arms": per_arm,
        "zero_fp": zero_fp,
        "exemplars": exemplars,
    }


# --------------------------------------------------------------------------------------
# G-J — decode health
# --------------------------------------------------------------------------------------
def _pass_timings(run: oi144.Run) -> list[float]:
    """Per-(doc, pass) wall-clock seconds, de-replicated (timing is stamped per chunk)."""
    by_key: dict[tuple, float] = {}
    for r in run.records:
        t = r.get("timing") or {}
        if t.get("elapsed_s") is None:
            continue
        by_key.setdefault((r.get("doc_id"), r.get("pass")), float(t["elapsed_s"]))
    return list(by_key.values())


def whitespace_runaway_count(run: oi144.Run) -> int:
    """Unparseable-tail responses (session-28 probe residual) — counted from
    ``invalid_reason`` text, quarantined record kinds, and manifest warnings matching
    runaway/whitespace/unparseable (module deviation 5: no first-class counter exists)."""
    n = 0
    seen_passes: set[tuple] = set()
    for r in run.records:
        reason = r.get("invalid_reason") or ""
        key = (r.get("doc_id"), r.get("pass"))
        if _RUNAWAY_RE.search(str(reason)) and key not in seen_passes:
            seen_passes.add(key)
            n += 1
    for kind, recs in run.other.items():
        if _RUNAWAY_RE.search(str(kind)):
            n += len(recs)
    for m in run.manifests:
        for w in m.get("warnings") or []:
            if _RUNAWAY_RE.search(str(w)):
                n += 1
    return n


def gate_j(runs_by_arm: Mapping[str, Sequence[oi144.Run]]) -> dict:
    """G-J: json_validity / truncation / salvage aggregation + decode-cost delta (wall-clock
    per pass, A1 vs A0) + the whitespace-runaway count per arm."""
    per_arm = {}
    for arm_label in ("A0", "A1", "A2"):
        runs = list(runs_by_arm.get(arm_label) or [])
        jv, trunc, salv, timings, runaway = [], 0.0, 0.0, [], 0
        for run in runs:
            stats = oi144._guard_stats(run, sorted(run.docs - {None}))
            jv.append(float(stats["json_validity"]))
            trunc += float(stats["truncation"])
            salv += float(stats["salvage"])
            timings.extend(_pass_timings(run))
            runaway += whitespace_runaway_count(run)
        per_arm[arm_label] = {
            "n_runs": len(runs),
            "json_validity_mean": _mean(jv),
            "truncation_total": trunc,
            "salvage_total": salv,
            "mean_pass_wall_clock_s": _mean(timings),
            "n_passes_timed": len(timings),
            "whitespace_runaway_count": runaway,
        }
    a0_t = per_arm["A0"]["mean_pass_wall_clock_s"]
    deltas = {}
    for arm_label in ("A1", "A2"):
        t = per_arm[arm_label]["mean_pass_wall_clock_s"]
        deltas[arm_label] = {
            "delta_s": t - a0_t,
            "ratio": (t / a0_t) if a0_t else None,
        }
    return {
        "verdict": "REPORT",
        "arms": per_arm,
        "decode_cost_delta_vs_a0": deltas,
        "runaway_basis": (
            "invalid_reason/quarantined-kind/manifest-warning text matching "
            "runaway|whitespace|unparseable (module deviation 5)"
        ),
    }


# --------------------------------------------------------------------------------------
# input loading
# --------------------------------------------------------------------------------------
def load_campaign_manifest(path: Path | str) -> dict:
    """The D2 campaign manifest: per-doc slice membership (+ the slice-H pair list).

    Contract (fail-loud): ``docs`` rows must carry ``doc_id`` and ``slice`` in
    {H, W, C}; ``slice_h_pairs`` (tcf-pairs shape: claim ids + ``scope_a``/``scope_b``)
    may ride the manifest or arrive via ``--slice-h-pairs``.
    """
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    docs = raw.get("docs") or []
    slice_docs: dict[str, list[str]] = {"H": [], "W": [], "C": []}
    slugs: dict[str, str] = {}
    filenames: dict[str, str] = {}
    for d in docs:
        sl = d.get("slice")
        if sl not in slice_docs:
            raise ValueError(
                f"campaign manifest doc {d.get('doc_id')!r} has slice {sl!r} — expected "
                "H/W/C on every row (plan §1: slice membership is PERSISTED in the manifest)"
            )
        doc_id = str(d.get("doc_id"))
        slice_docs[sl].append(doc_id)
        if d.get("slug"):
            slugs[doc_id] = str(d["slug"])
        # `doc` is the real corpus FILENAME; `slug` is its dot-flattened driver-safe form
        # ("f4-quay-scope-watch-en.txt" → "f4-quay-scope-watch-en-txt"). The slice-W gold
        # join is on the filename — see the note in `score` (OI-206).
        if d.get("doc"):
            filenames[doc_id] = str(d["doc"])
    if not docs:
        raise ValueError(f"campaign manifest {path} carries no docs — refusing a vacuous stratum")
    return {
        "raw": raw,
        "slice_docs": slice_docs,
        "slugs": slugs,
        "filenames": filenames,
        "slice_h_pairs": list(raw.get("slice_h_pairs") or []),
    }


def group_runs_by_arm(
    runs: Sequence[oi144.Run], arm_names: Mapping[str, str] = DEFAULT_ARM_NAMES
) -> dict[str, list[oi144.Run]]:
    """{A0: [3 replicates], A1: [run], A2: [run]} with loud replicate-count warnings."""
    by_name: dict[str, list[oi144.Run]] = defaultdict(list)
    for r in runs:
        by_name[str(r.arm)].append(r)
    out: dict[str, list[oi144.Run]] = {}
    for label, name in arm_names.items():
        out[label] = sorted(by_name.get(name, []), key=lambda r: r.run_tag)
    return out


def _load_json(path: str | Path | None) -> Any | None:
    if path is None:
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _load_jsonl(path: str | Path | None) -> list[dict] | None:
    if path is None:
        return None
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def _load_chunk_texts(path: str | Path | None) -> dict[str, str] | None:
    """Optional chunk-text sidecar: JSONL of {chunk_id, text, section_path?}."""
    rows = _load_jsonl(path)
    if rows is None:
        return None
    out = {}
    for r in rows:
        parts = [str(r.get("text") or "")]
        if r.get("section_path"):
            parts.append(str(r["section_path"]))
        out[str(r.get("chunk_id"))] = " \n ".join(parts)
    return out


# --------------------------------------------------------------------------------------
# scorecard
# --------------------------------------------------------------------------------------
def _fmt_rate(value: Any) -> str:
    return f"{value:.4f}" if isinstance(value, int | float) else "n/a"


def score(
    runs: Sequence[oi144.Run],
    manifest: Mapping,
    worldspec: Mapping,
    *,
    contradiction_gold: Sequence[Mapping] | None = None,
    slice_h_pairs: Sequence[Mapping] | None = None,
    baseline_claims: Mapping[str, Mapping] | None = None,
    chunk_texts: Mapping[str, str] | None = None,
    gost_gold: Mapping | None = None,
    exemplar_classification: Mapping | None = None,
    arm_names: Mapping[str, str] = DEFAULT_ARM_NAMES,
) -> dict:
    runs_by_arm = group_runs_by_arm(runs, arm_names)
    warnings: list[str] = []
    if len(runs_by_arm.get("A0") or []) != EXPECTED_A0_REPLICATES:
        warnings.append(
            f"A0 has {len(runs_by_arm.get('A0') or [])} replicate(s), plan D4 expects "
            f"{EXPECTED_A0_REPLICATES} — the G-S3 noise floor is degraded"
        )
    for label in ("A1", "A2"):
        n = len(runs_by_arm.get(label) or [])
        if n != 1:
            warnings.append(f"{label} has {n} run(s), plan D4 expects a single run")

    slice_docs: Mapping[str, list[str]] = manifest["slice_docs"]
    # The W2 worldspec's facts carry `docs[]` as corpus PATHS, so the slice-W gold join is
    # on the doc FILENAME. The manifest's `slug` is dot-flattened
    # ("f4-quay-scope-watch-en-txt"), which matched 0 of the expected 81 gold facts and made
    # G-S2 vacuous (OI-206 defect-1 root cause); prefer `filenames`, keep the slug as the
    # fallback for manifests written before it was recorded.
    filenames: Mapping[str, str] = manifest.get("filenames") or {}
    slice_w_basenames = {
        Path(filenames.get(d) or manifest["slugs"].get(d, d)).name for d in slice_docs.get("W", [])
    }
    pairs = list(slice_h_pairs if slice_h_pairs is not None else manifest["slice_h_pairs"])

    cells = offline_cells(runs_by_arm)
    h3 = {
        label: h3_census([c for r in runs_by_arm.get(label) or [] for c in _run_claims(r)])
        for label in ("A0", "A1", "A2")
    }
    s1 = gate_s1(runs_by_arm, pairs, slice_docs.get("H", []), baseline_claims=baseline_claims)
    s2 = gate_s2(runs_by_arm, worldspec, slice_docs, slice_w_basenames, chunk_texts=chunk_texts)
    s3 = {
        label: gate_s3(runs_by_arm, dict(slice_docs), label, gost_gold=gost_gold)
        for label in ("A1", "A2")
    }
    p = gate_p(runs_by_arm, contradiction_gold, exemplar_classification=exemplar_classification)
    j = gate_j(runs_by_arm)

    h3_nontrivial = any(v["groups_flagged"] for v in h3.values())
    rows = [
        {
            "gate": "offline-cells",
            "verdict": "REPORT",
            "blocks_flip": False,
            "evidence": f"{len(cells)} cells (3 arms × 2 vote rules × fold off/on)",
        },
        {
            "gate": "G-S1",
            "verdict": s1["verdict"],
            "blocks_flip": False,
            "evidence": f"denominators {s1['denominators']} (expected 65/25/5)",
        },
        {
            "gate": "G-S2",
            "verdict": s2["verdict"],
            "blocks_flip": False,
            "evidence": (
                "; ".join(s2["pending_reasons"])
                if s2["pending_reasons"] and s2["verdict"] != "FAIL"
                else (
                    "wrong-scope tolerant (decision) A1 "
                    f"{_fmt_rate(s2['a2_vs_a1_wrong_scope']['a1_tolerant'])} / A2 "
                    f"{_fmt_rate(s2['a2_vs_a1_wrong_scope']['a2_tolerant'])}, gap "
                    f"{s2['a2_vs_a1_wrong_scope']['band']['gap']:+.4f} vs band "
                    f"{s2['a2_vs_a1_wrong_scope']['band']['band']:.4f}; strict (record) A1 "
                    f"{_fmt_rate(s2['a2_vs_a1_wrong_scope']['a1'])} / A2 "
                    f"{_fmt_rate(s2['a2_vs_a1_wrong_scope']['a2'])}; arbitrated vote rule = "
                    f"{s2['vote_rule_arbitration']['arbitrated_rule']}"
                )
            ),
        },
        *[
            {
                "gate": f"G-S3[{label}]",
                "verdict": s3[label]["verdict"],
                "blocks_flip": False,
                "evidence": "; ".join(s3[label]["failures"]) or "all guard bands hold vs A0 ×3",
            }
            for label in ("A1", "A2")
        ],
        {
            "gate": "G-P",
            "verdict": p["verdict"],
            "blocks_flip": False,
            "evidence": "; ".join(p["failures"]) or "double-encode + fold tables reported",
        },
        {
            "gate": "G-P-0FP",
            "verdict": p["zero_fp"].get("verdict", "PENDING"),
            "blocks_flip": True,
            "evidence": (
                f"fp_count={p['zero_fp'].get('fp_count', 'n/a')} over "
                f"{p['zero_fp'].get('gold_tension_pairs', 'n/a')} gold tension pairs"
            ),
        },
        {
            "gate": "G-J",
            "verdict": j["verdict"],
            "blocks_flip": False,
            "evidence": (
                f"decode-cost A1 ratio {j['decode_cost_delta_vs_a0']['A1']['ratio']}; "
                f"runaways {[j['arms'][a]['whitespace_runaway_count'] for a in ('A0', 'A1', 'A2')]}"
            ),
        },
        {
            "gate": "H3",
            "verdict": "NON-TRIVIAL — same-pass guard SHIPPED (vote + replay skip these groups)"
            if h3_nontrivial
            else "TRIVIAL",
            "blocks_flip": True,
            "evidence": ", ".join(
                f"{label}: {h3[label]['groups_flagged']} groups "
                f"(guard would skip {h3[label]['groups_guard_would_skip']}; "
                f"none-stripped {h3[label]['scope_none_stripped']})"
                for label in ("A0", "A1", "A2")
            ),
            # Verdict-time context (review round-6 finding 2, measured on real a0-r1
            # records): the baseline 147 flagged groups decompose 92 same-keys-
            # different-values (the genuine two-fact class, e.g. per-season
            # {"year": …} table rows) / 25 disjoint-key-sets / 30 subset-related
            # key-sets. The subset class is arguably scope-DETAIL jitter of one fact
            # conservatively skipped — the skip direction is safe (no rewrite, never a
            # dropped claim). Zero case-only value-jitter groups were found (the
            # hypothesized false-skip class is empirically empty on baseline).
            "notes": "147-group baseline decomposition: 92 two-fact / 25 disjoint-keys /"
            " 30 subset-keys; 0 value-case jitter (review round 6)",
        },
    ]
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "plan": "docs/plans/session-28/2026-08-06-scope-polarity-factorial-ab-plan.md §2 D3",
        "arm_names": dict(arm_names),
        "runs": {label: [r.run_tag for r in rs] for label, rs in runs_by_arm.items()},
        "warnings": warnings,
        "offline_cells": cells,
        "h3_census": h3,
        "gates": {"G-S1": s1, "G-S2": s2, "G-S3": s3, "G-P": p, "G-J": j},
        "rows": rows,
    }


def _md_rows(rows: Sequence[Mapping]) -> list[str]:
    lines = [
        "| gate | verdict | blocks flip | evidence |",
        "|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['gate']} | {r['verdict']} | {'**YES**' if r['blocks_flip'] else 'no'} "
            f"| {r['evidence']} |"
        )
    return lines


def write_scorecard(card: Mapping, out_dir: Path | str) -> dict[str, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / "scope-ab-scorecard.json"
    json_path.write_text(
        json.dumps(card, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )
    lines = [
        "# Scope/polarity factorial A/B scorecard (session 28, plan D3)",
        "",
        f"Generated: {card.get('generated_at')}",
        "",
        "## Gate rows",
        "",
        *_md_rows(card.get("rows") or []),
        "",
        "## Offline cells (post-vote scope-emission rate, replicate mean)",
        "",
        "| arm | rule | fold | rate | groups | rewritten |",
        "|---|---|---|---|---|---|",
    ]
    for c in card.get("offline_cells") or []:
        lines.append(
            f"| {c['arm']} | {c['rule']} | {'on' if c['fold'] else 'off'} "
            f"| {c['post_vote_scope_emission_rate_mean']:.4f} | {c['n_groups_mean']:.1f} "
            f"| {c['members_rewritten_mean']:.1f} |"
        )
    for w in card.get("warnings") or []:
        lines += ["", f"⚠ {w}"]
    md_path = out / "scope-ab-scorecard.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"json": json_path, "md": md_path}


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------
def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__ and __doc__.splitlines()[0])
    ap.add_argument("--runs", nargs="+", required=True, help="driver-output JSONL files")
    ap.add_argument("--campaign-manifest", required=True)
    ap.add_argument("--w2-worldspec", default="eval/synthetic-run/worldspec-w2.json")
    ap.add_argument("--contradiction-gold", default="eval/gold/contradiction/pairs.jsonl")
    ap.add_argument("--slice-h-pairs", help="JSON/JSONL pair list (overrides the manifest's)")
    ap.add_argument("--baseline-claims", help="JSON {claim_id: claim payload} for G-S1 clearance")
    ap.add_argument("--chunk-texts", help="JSONL {chunk_id, text, section_path?} for attestation")
    ap.add_argument("--gost-gold", help="JSON {v1:{recall,precision}, arm:{...}} for the G4 band")
    ap.add_argument("--exemplars", help="JSON hand classification of the three G-P exemplars")
    ap.add_argument("--arm-a0", default=DEFAULT_ARM_NAMES["A0"])
    ap.add_argument("--arm-a1", default=DEFAULT_ARM_NAMES["A1"])
    ap.add_argument("--arm-a2", default=DEFAULT_ARM_NAMES["A2"])
    ap.add_argument("--out-dir", default="docs/progress/session-28/scope-ab")
    args = ap.parse_args(argv)

    runs = oi144.load_runs([Path(p) for p in args.runs])
    manifest = load_campaign_manifest(args.campaign_manifest)
    worldspec = _load_json(args.w2_worldspec) or {}
    gold_pairs = _load_jsonl(args.contradiction_gold)
    pairs = None
    if args.slice_h_pairs:
        text = Path(args.slice_h_pairs).read_text(encoding="utf-8").lstrip()
        pairs = json.loads(text) if text.startswith("[") else _load_jsonl(args.slice_h_pairs)
        if isinstance(pairs, list):
            pairs = [p for p in pairs if p.get("ttype") == "hard" or "ttype" not in p]

    card = score(
        runs,
        manifest,
        worldspec,
        contradiction_gold=gold_pairs,
        slice_h_pairs=pairs,
        baseline_claims=_load_json(args.baseline_claims),
        chunk_texts=_load_chunk_texts(args.chunk_texts),
        gost_gold=_load_json(args.gost_gold),
        exemplar_classification=_load_json(args.exemplars),
        arm_names={"A0": args.arm_a0, "A1": args.arm_a1, "A2": args.arm_a2},
    )
    paths = write_scorecard(card, args.out_dir)
    print(f"scorecard: {paths['json']}")
    print(f"           {paths['md']}")
    for row in card["rows"]:
        flip = " [BLOCKS FLIP]" if row["blocks_flip"] else ""
        print(f"  {row['gate']:>14}: {row['verdict']}{flip}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
