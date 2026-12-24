#!/usr/bin/env python3
"""TC-FA-6 — the Farsi language spot check's scorer (lane fa-cards, session 142). REPORT-ONLY. Zero model calls.

What it is: the shipped spot-check instrument (``eval/tools/lang_spot_check.py``, rule ``spot-check-S-ranges-v2``:
fact_match policy S, tier 1, ranges, macro recall, R-2 + the recall-only arm, n >= 150) with three registered additions,
none of which edits a shipped file:

1. ``fa-view-1`` (``fa_view.py``): every pair is matched under three orthographic views and takes its best verdict; the
   lane-merge key is built under the ``solid`` view. Applied to BOTH arms (a no-op on Latin / Han text; probe p02).
   Decision order per pair: MATCH in any view; else NO_MATCH in a folded view; else UNDECIDED (:func:`view_pair`).
2. units: every cell holding at least ``DECISIVE_N`` sampled claims at both arms (and powered by the shipped floor of
   150 on the silver denominator) is its own unit; every other cell is pooled into ONE unit, ``pooled-residual``, read
   against the pooled per-cell controls (each control is kind-matched to its own cell, so the pool is matched stratum
   by stratum on source type and kind) and only if the pool itself reaches ``DECISIVE_N``.
3. ``fa-language-rule-1`` (:func:`language_verdict`): the verdict for the LANGUAGE, which the shipped rule does not
   define (it writes rows per cell).

Nothing is written to any database and ``write-gates`` refuses the output (its ``rule_id`` is not in the shipped
registry, and the rule is report-only by owner ruling R-131-13).

Usage (the reading; every path is a run directory in the shipped layout: sample.jsonl, parity-en.jsonl,
chunk-claims.jsonl, parity-chunk-claims.jsonl, lane-pool*.jsonl, pass1/ pass2/ pass3/):

    PYTHONPATH=$PWD/src:$PWD/eval/tools python eval/tools/tc_fa_6_score.py \
        --run-dir <dir> [--run-dir <dir> ...] --population <population.json> \
        --machine <machine.json> [--machine <machine.json> ...]   (exactly ONE per --run-dir) \
        --identity <identity.json> --precondition NAME=true|false (each of the five hand-stated names) \
        --out <scores-fa.json>

``population.json`` = {"<source_type>": <fa claims in that cell on the store>, ...} — the G-2 census of EVERY cell
that holds a Farsi claim, drawn or not: the coverage floor is read over all of it (review r1 finding 2).
``identity.json`` = the store and the extractor the reading is OF (``IDENTITY_KEYS``), written by
``tc_fa_6_identity.py`` from one bounded read-only statement over the drawn claim ids; it is copied into the scores
file, and the precondition ``one-extractor-version`` is COMPUTED from it, never typed (review r1 finding 3).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import random
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import fa_view
import lang_spot_check as L

from km.claims import fact_match as fm

#: r2 (PREREG revision r3, controller decision D-149): the silver is built from TWO pass-1 lanes merged by
#: :func:`union_pass1`; r1 had one pass-1 lane. Nothing else of the rule moved.
RULE_ID = "tc-fa-6-r2"
SHIPPED_RULE_ID = L.RULE_ID
LANGUAGE_RULE_ID = "fa-language-rule-1"
#: The pooled unit of the cells that are individually under-powered.
RESIDUAL = "pooled-residual"
#: PASS needs the units that read PASS to hold at least this share of the language's claims. A pre-registered
#: CONVENTION (a majority), not a measured value.
COVERAGE_FLOOR = 0.50
#: The DECISIVE SIZE (probe p03): the smallest number of sampled claims per unit at which the whole rule reads the true
#: verdict at least 0.95 of the time on every real proxy profile, known-better and known-worse. A cell below it is not a
#: unit of its own (it pools into the residual), and a residual below it is not read. Stricter than the shipped floor
#: ``lang_spot_check.MIN_CELL_N`` = 150, which still applies to the silver denominator.
DECISIVE_N = 350
#: Graded known-bad arms synthesized in the REAL outputs (owner ruling R-139-13): (share of the chunk's claims
#: dropped, share of the sampled claims whose value is swapped for another value on the same chunk).
GRADES: dict[str, tuple[float, float]] = {
    "G1": (0.15, 0.10),
    "G2": (0.30, 0.25),
    "G3": (0.45, 0.40),
    "G4": (0.60, 0.50),
    "G5": (0.80, 0.70),
}
#: The grade the instrument must read FAIL in every unit it reads, or it is blind on this data (NO READING). G5 only:
#: with G4 also required (the first registration) the check itself made the rule unrepeatable on known-better
#: profiles — 4 to 17 % of simulated readings of an extractor exactly as good as English were refused as "blind" at
#: n = 400 (probes/p03_r1_mustfail_g4_g5.out). G4 is the known-worse case of C4 and is REPORTED in every reading.
MUST_FAIL_GRADES: tuple[str, ...] = ("G5",)
KB_SEED = 20261111
#: The six registered preconditions (PREREG-TC-FA-6 section 2, P1..P6). A reading is NO READING unless EVERY one is
#: stated and true: a name that is not given is NOT met (review r1 finding 3: ``all({}.values())`` is True).
REQUIRED_PRECONDITIONS: tuple[str, ...] = (
    "fa25-pilot-pass",
    "grounding-fold-live",
    "one-extractor-version",
    "control-ruled",
    "same-sitting",
    "reviewed-and-tagged",
)
#: Computed by the scorer from the store identity; passing one by hand is refused.
COMPUTED_PRECONDITIONS: tuple[str, ...] = ("one-extractor-version",)
#: What names the store and the extractor the reading is OF (card C0); every key is required and is copied into the
#: scores file. ``extractor_versions`` = {version stamp: drawn claims carrying it}.
IDENTITY_KEYS: tuple[str, ...] = (
    "database",
    "migrations",
    "manifest_sha256",
    "git_sha",
    "extractor_versions",
)

_SHIPPED_PAIR = L._pair
_SHIPPED_NORM = L._norm


# ------------------------------------------------------------------------------------------------ the view


def _viewed(f: L.SilverFact, c: L.SampledClaim, text: str, name: str):
    v = fa_view.view_text
    return (
        L.SilverFact(
            f.chunk_id,
            v(f.entity_surface, name),
            v(f.attribute, name),
            v(f.value_raw, name),
            v(f.quote, name),
        ),
        dataclasses.replace(
            c,
            entity_surface=v(c.entity_surface, name),
            attribute=v(c.attribute, name),
            value_raw=v(c.value_raw, name),
            quote=v(c.quote, name),
        ),
        v(text, name),
    )


def view_pair(f: L.SilverFact, c: L.SampledClaim, text: str, cache: dict) -> str:
    """The pair's verdict under ``fa-view-1``: the shipped policy-S pairing run under each view, combined as

    1. MATCH when ANY view (identity, split, solid) reads MATCH — a shipped MATCH is never lost;
    2. otherwise NO_MATCH when a FOLDED view (split or solid) reads NO_MATCH — the folded views are the informed
       ones: a pair the shipped pairing left UNDECIDED only because a re-typed quote or value could not be located
       is decided by the view in which it IS located;
    3. otherwise UNDECIDED. An identity-only NO_MATCH does not carry (identity reads the Arabic decimal separator
       as two numbers, which is the artefact the view removes).

    A view whose strings equal an earlier view's is not re-evaluated (identical inputs give the identical verdict),
    so on text with nothing to fold the result IS the shipped verdict.

    Each view has ITS OWN memo (``cache[("fa-view-1", <view>)]``): the shipped memo key holds the chunk id and the
    two sides' strings but not the text, so a memo shared across views returned the identity view's verdict for a
    folded view whenever only the chunk TEXT carried the spelling class (review r1 finding 1, reviewer probe rv01).
    Within one view a chunk id always has one text, so the shipped key is sound there."""
    by_view: dict[str, str] = {}
    seen: dict[tuple, str] = {}
    for name in fa_view.VIEWS:
        vf, vc, vt = _viewed(f, c, text, name)
        key = (
            vt,
            (vf.entity_surface, vf.attribute, vf.value_raw, vf.quote),
            (vc.entity_surface, vc.attribute, vc.value_raw, vc.quote),
        )
        if key not in seen:
            seen[key] = _SHIPPED_PAIR(vf, vc, vt, cache.setdefault((fa_view.VIEW_ID, name), {}))
        by_view[name] = seen[key]
        if by_view[name] == "MATCH":
            return "MATCH"
    if len(seen) == 1:
        return by_view["identity"]
    if "NO_MATCH" in (by_view["split"], by_view["solid"]):
        return "NO_MATCH"
    return "UNDECIDED"


@contextmanager
def fa_view_pairing() -> Iterator[None]:
    """Inside the block the shipped scorer pairs through :func:`view_pair`; the shipped function is restored after."""
    L._pair = view_pair
    try:
        yield
    finally:
        L._pair = _SHIPPED_PAIR


def _fa_norm(s: str | None) -> str:
    return _SHIPPED_NORM(fa_view.merge_key_text(s or ""))


def union_pass1(
    lane_a: list[dict], lane_b: list[dict], texts: dict[str, str]
) -> tuple[list[dict], dict[str, int]]:
    """The pass-1 UNION of PREREG r3 (D-149), built BEFORE pass 2 so the audit lanes see each fact once.

    Lane A's rows are kept in their order, one per solid-view merge key (the key :func:`merge_lanes_fa` uses: chunk,
    entity, attribute, value under ``fa-view-1``'s solid view and the shipped normaliser). A lane-B row is ADDED only
    when (1) its key is not already kept and (2) it is not a NEAR-DUPLICATE: no kept row on the same chunk pairs with
    it as a MATCH under the registered view pairing (:func:`view_pair`, policy S, with the chunk text) — that catches
    the same fact re-spelled or with its attribute worded differently, which the key cannot. A lane-B row whose best
    pairing with a kept row is UNDECIDED is KEPT and counted (``b_added_undecided``): it stays in the silver when pass 2
    confirms it (the pinned pass-2 rubric has no duplicate verdict). Deterministic: no randomness, lane A first.
    Returns (union rows, counts)."""

    def key(r: dict) -> tuple[str, str, str, str]:
        return (
            str(r["chunk_id"]),
            _fa_norm(r.get("entity_surface")),
            _fa_norm(r.get("attribute")),
            _fa_norm(r.get("value_raw")),
        )

    def as_fact(r: dict) -> L.SilverFact:
        return L.SilverFact(
            str(r["chunk_id"]),
            str(r.get("entity_surface", "")),
            str(r.get("attribute", "")),
            str(r.get("value_raw", "")),
            str(r.get("quote", "")),
        )

    def as_claim(r: dict) -> L.SampledClaim:
        return L.SampledClaim(
            claim_id="-",
            doc_id="-",
            sha256="-",
            chunk_id=str(r["chunk_id"]),
            source_type="-",
            kind="text",
            language="",
            entity_surface=str(r.get("entity_surface", "")),
            attribute=str(r.get("attribute", "")),
            value_raw=str(r.get("value_raw", "")),
            quote=str(r.get("quote", "")),
            char_start=0,
            char_end=0,
        )

    kept: list[dict] = []
    keys: set[tuple[str, str, str, str]] = set()
    by_chunk: dict[str, list[dict]] = {}
    for r in lane_a:
        if key(r) not in keys:
            keys.add(key(r))
            kept.append(r)
            by_chunk.setdefault(str(r["chunk_id"]), []).append(r)
    counts = {
        "lane_a": len(lane_a),
        "lane_b": len(lane_b),
        "b_same_key": 0,
        "b_near_duplicate": 0,
        "b_added": 0,
        "b_added_undecided": 0,
    }
    cache: dict = {}
    for r in lane_b:
        if key(r) in keys:
            counts["b_same_key"] += 1
            continue
        cid = str(r["chunk_id"])
        text = texts[cid]
        best = L._best(
            view_pair(as_fact(k), as_claim(r), text, cache) for k in by_chunk.get(cid, [])
        )
        if best == "MATCH":
            counts["b_near_duplicate"] += 1
            continue
        keys.add(key(r))
        kept.append(r)
        by_chunk.setdefault(cid, []).append(r)
        counts["b_added"] += 1
        counts["b_added_undecided"] += int(best == "UNDECIDED")
    counts["union"] = len(kept)
    return kept, counts


def merge_lanes_fa(root: Path) -> list[L.SilverFact]:
    """The shipped blind 2-of-3 merge with its key built under the ``solid`` view, so an audit echo that re-types a
    row with Arabic yeh / kaf, without the ZWNJ or with ASCII digits still names the row it audits. Everything else —
    the echo-coverage refusal included — is the shipped merge."""
    L._norm = _fa_norm
    try:
        return L.merge_lanes(root)
    finally:
        L._norm = _SHIPPED_NORM


def score_arm(
    *, silver, claims, sampled, texts, cache: dict | None = None, view: bool = True
) -> L.ArmScore:
    """One arm's reading at both range ends: the shipped ``score`` under the view pairing (``view=False`` = shipped)."""
    if not view:
        return L.score(silver=silver, claims=claims, sampled=sampled, texts=texts, cache=cache)
    with fa_view_pairing():
        return L.score(silver=silver, claims=claims, sampled=sampled, texts=texts, cache=cache)


# ----------------------------------------------------------------------------------------------- the units


def pool_arms(arms: list[L.ArmScore]) -> L.ArmScore:
    """ONE arm from the per-chunk count rows of several (the pooled residual)."""
    return L.arm_from_counts([row for a in arms for row in a.counts])


def unit_verdicts(
    per_cell: dict[str, L.ArmScore],
    control: dict[str, L.ArmScore],
    *,
    recall_only_delta: float | None,
    decisive_n: int = DECISIVE_N,
) -> dict:
    """Cell range verdicts by the SHIPPED rule, then the units: each cell holding at least ``decisive_n`` sampled
    claims at both arms and powered by the shipped floor is its own unit; every other cell pools into the residual,
    which is read only if the POOL reaches ``decisive_n``. Membership depends on the denominators only, never on a
    reading. A cell's verdict word is the shipped one, or UNDER_POWERED when the cell is below the decisive size."""
    missing = sorted(set(per_cell) - set(control))
    if missing:
        raise ValueError(f"no EN control for cell(s) {missing}: the bar IS the control")
    shipped = L.range_verdicts(
        language="fa",
        per_cell=per_cell,
        control=control,
        eval_run_id="tc-fa-6",
        recall_only_delta=recall_only_delta,
    )

    def _small(target: L.ArmScore, ctl: L.ArmScore) -> bool:
        return min(target.lower.n_claims, ctl.lower.n_claims) < decisive_n

    cells: dict[str, str] = {
        st: ("UNDER_POWERED" if _small(per_cell[st], control[st]) else v)
        for st, v in shipped["verdict"].items()
    }
    members = sorted(st for st, v in cells.items() if v == "UNDER_POWERED")
    # The pool concatenates per-cell rows, so it is matched stratum by stratum ONLY when every member's control is
    # the size of its target (the registered kind-matched draw gives exactly that, or refuses). With unequal arms
    # the two pooled arms are different mixes of source types: a pool can FAIL at exact per-cell parity and PASS
    # well below it (review r1 finding 10, reviewer probe rv02). Refuse rather than read.
    unequal = {
        st: (per_cell[st].lower.n_claims, control[st].lower.n_claims)
        for st in members
        if per_cell[st].lower.n_claims != control[st].lower.n_claims
    }
    if unequal:
        raise ValueError(
            f"pooled member(s) with unequal arms {unequal} (target, control sampled claims): the pooled residual "
            "is matched cell by cell only when each control is the size of its target"
        )
    units = {st: v for st, v in cells.items() if v != "UNDER_POWERED"}
    residual: dict = {
        "members": members,
        "verdict": None,
        "n_claims": 0,
        "n_silver": 0,
        "ends": None,
    }
    if members:
        pooled = pool_arms([per_cell[st] for st in members])
        pooled_control = pool_arms([control[st] for st in members])
        r = L.range_verdicts(
            language="fa",
            per_cell={RESIDUAL: pooled},
            control={RESIDUAL: pooled_control},
            eval_run_id="tc-fa-6",
            recall_only_delta=recall_only_delta,
        )
        residual.update(
            verdict="UNDER_POWERED" if _small(pooled, pooled_control) else r["verdict"][RESIDUAL],
            n_claims=pooled.lower.n_claims,
            n_silver=pooled.lower.n_silver,
            ends=r["ends"],
            readings={end: dataclasses.asdict(pooled.end(end)) for end in L.ENDS},
            control={end: dataclasses.asdict(pooled_control.end(end)) for end in L.ENDS},
        )
        units[RESIDUAL] = residual["verdict"]
    return {
        "cells": cells,
        "ends": shipped["ends"],
        "residual": residual,
        "units": units,
        "decisive_n": decisive_n,
    }


def check_preconditions(preconditions: dict[str, bool]) -> tuple[bool, str | None]:
    """(met, reason). Met only when EVERY registered name is present and true. A name that is not registered refuses
    (a typo must not read as a precondition nobody registered)."""
    unknown = sorted(set(preconditions) - set(REQUIRED_PRECONDITIONS))
    if unknown:
        raise ValueError(
            f"{unknown}: not a registered precondition (registered: {list(REQUIRED_PRECONDITIONS)})"
        )
    missing = [n for n in REQUIRED_PRECONDITIONS if n not in preconditions]
    false = [n for n in REQUIRED_PRECONDITIONS if preconditions.get(n) is False]
    if not missing and not false:
        return True, None
    parts = []
    if missing:
        parts.append(f"not stated {missing}")
    if false:
        parts.append(f"false {false}")
    return False, "registered precondition(s) " + "; ".join(parts)


def validate_identity(identity: dict) -> dict:
    """The store identity with every registered key, or a refusal naming the first one missing."""
    for key in IDENTITY_KEYS:
        if key not in identity or identity[key] in (None, ""):
            raise ValueError(f"store identity lacks {key!r} (required: {list(IDENTITY_KEYS)})")
    if not isinstance(identity["extractor_versions"], dict):
        raise ValueError(
            "store identity: 'extractor_versions' must map version stamp -> drawn claims"
        )
    return {k: identity[k] for k in IDENTITY_KEYS}


def stamp_version_part(stamp: str) -> str:
    """The extractor-version part of a stored claim stamp: the text after its LAST ``/``.

    Claims are stamped from km.toml ``[extraction].extractor_version``, which carries the model/quant prefix
    (``"<model>/<EXTRACTOR_VERSION>"``); the same rule ties the two in tests/unit/claims/
    test_extractor_prompt_version_pin.py. A stamp without a ``/`` is its own version part."""
    return stamp.rsplit("/", 1)[-1]


def extractor_version_ok(identity: dict, *, live: str) -> tuple[bool, str | None]:
    """P3 / V5, computed: every drawn claim carries ONE extractor stamp and its version part is the live constant.

    F2 (READINGS-PLAN.txt, D-101): the full stamp was compared with the bare constant, so P3 failed on every real
    store. ONE full stamp is still required (two models under one version part are two extractors); only the
    comparison with the constant reads the stamp's version part (:func:`stamp_version_part`)."""
    versions = {str(k): int(v) for k, v in identity["extractor_versions"].items() if int(v) > 0}
    if not versions:
        return False, "no extractor version was read for the drawn claims"
    if len(versions) > 1:
        return (
            False,
            f"the drawn claims carry {len(versions)} extractor versions {sorted(versions)}",
        )
    (only,) = versions
    part = stamp_version_part(only)
    if part != live:
        return (
            False,
            f"the drawn claims carry {only!r} (version part {part!r}), "
            f"not the live EXTRACTOR_VERSION {live!r}",
        )
    return True, None


def language_verdict(
    unit_result: dict,
    population: dict[str, int],
    *,
    machine_ok: bool = True,
    preconditions_ok: bool = True,
    precondition_reason: str | None = None,
    instrument_sees_known_bad: bool = True,
    coverage_floor: float = COVERAGE_FLOOR,
) -> dict:
    """``fa-language-rule-1``. In order:

    1. a machine-leg span mismatch, an unmet precondition, or an instrument that does not FAIL its own must-fail
       known-bad grades -> NO READING;
    2. any unit FAIL (both range ends) -> FAIL;
    3. any powered unit INCONCLUSIVE (the ends disagree) -> NO READING;
    4. no unit PASS -> NO READING;
    5. the PASS units hold less than ``coverage_floor`` of the language's claims ON THE STORE -> NO READING. The
       denominator is the whole census ``population``: a cell that holds Farsi claims and was not drawn counts
       against coverage and is listed (review r1 finding 2);
    6. otherwise PASS.
    """
    units: dict[str, str] = unit_result["units"]
    members: list[str] = list(unit_result["residual"]["members"])
    cells = sorted((set(units) - {RESIDUAL}) | set(members))
    unknown = sorted(set(cells) - set(population))
    if unknown:
        raise ValueError(f"cell(s) {unknown} are not in the population census")
    not_drawn = sorted(set(population) - set(cells))
    total = sum(int(v) for v in population.values())

    def _pop(unit: str) -> int:
        return sum(int(population[c]) for c in (members if unit == RESIDUAL else [unit]))

    passing = sorted(u for u, v in units.items() if v == "PASS")
    coverage = round(sum(_pop(u) for u in passing) / total, 4) if total else 0.0
    unmeasured = sorted(
        c
        for c in cells
        if (units.get(RESIDUAL) if c in members else units.get(c)) == "UNDER_POWERED"
    ) + [f"{c} (not drawn)" for c in not_drawn]
    out = {
        "rule_id": LANGUAGE_RULE_ID,
        "units": dict(sorted(units.items())),
        "coverage": coverage,
        "coverage_floor": coverage_floor,
        "unmeasured_cells": unmeasured,
        "not_drawn_cells": not_drawn,
        "population_total": total,
    }

    def _done(verdict: str, reason: str) -> dict:
        return {**out, "verdict": verdict, "reason": reason}

    if not machine_ok:
        return _done(
            "NO READING",
            "machine leg: span identity below 100 % (an invariant-1 incident, not a language finding)",
        )
    if not preconditions_ok:
        return _done("NO READING", precondition_reason or "a registered precondition is not met")
    if not instrument_sees_known_bad:
        return _done(
            "NO READING", "the instrument does not FAIL its must-fail known-bad grades on this data"
        )
    failing = sorted(u for u, v in units.items() if v == "FAIL")
    if failing:
        return _done("FAIL", f"unit(s) {failing} FAIL at both range ends")
    split = sorted(u for u, v in units.items() if v == "INCONCLUSIVE")
    if split:
        return _done("NO READING", f"unit(s) {split}: the range ends disagree")
    if not passing:
        return _done("NO READING", "no unit reaches the decisive size with powered denominators")
    if coverage < coverage_floor:
        return _done(
            "NO READING",
            f"the PASS units hold {coverage} of the claims, below the floor {coverage_floor}",
        )
    return _done("PASS", f"every powered unit PASSES at both range ends; coverage {coverage}")


# ------------------------------------------------------------------------- graded known-bad (R-139-13)


def degrade(sample, claims, *, grade: str, seed: int = KB_SEED):
    """A graded known-WORSE extractor synthesized in the real OUTPUTS: drop a share of the chunk's claims and swap
    the value of a share of the sampled claims for another value on the same chunk. Inputs are not mutated. Seeded.
    The session-131 arm (eval/reports/session-131/d2p/probes/p09_policy_s_frozen.py ``degrade``) is grade G4."""
    drop, swap = GRADES[grade]
    rng = random.Random(f"{seed}:{grade}")
    by_chunk: dict[str, list] = {}
    for c in claims:
        by_chunk.setdefault(c.chunk_id, []).append(c)
    kept = [c for c in claims if rng.random() >= drop]
    new_sample = []
    for s in sample:
        others = [
            c for c in by_chunk.get(s.chunk_id, []) if L._norm(c.value_raw) != L._norm(s.value_raw)
        ]
        if others and rng.random() < swap:
            s = dataclasses.replace(s, value_raw=rng.choice(others).value_raw)
        new_sample.append(s)
    ids = {s.claim_id for s in new_sample}
    return new_sample, [c for c in kept if c.claim_id not in ids] + new_sample


# --------------------------------------------------------------------------------------------- the reading


@dataclasses.dataclass
class Cell:
    sample: list
    parity: list
    claims: list
    parity_claims: list
    silver: list
    texts: dict[str, str]


def load_run_dir(root: Path) -> dict[str, Cell]:
    """One run directory -> its cells by source type."""
    sample = L.load_sample(root / "sample.jsonl", with_canon=False)
    parity = L.load_sample(root / "parity-en.jsonl", with_canon=False)
    claims = L.load_sample(root / "chunk-claims.jsonl", with_canon=False)
    parity_claims = L.load_sample(root / "parity-chunk-claims.jsonl", with_canon=False)
    silver = merge_lanes_fa(root)
    texts = L.load_chunk_texts(sorted(root.glob("lane-pool*.jsonl")), [*sample, *parity])
    out: dict[str, Cell] = {}
    by_st = L._by_source_type(sample)
    parity_st = L._by_source_type(parity)
    for st, rows in sorted(by_st.items()):
        if st not in parity_st:
            raise SystemExit(f"{root}: cell {st!r} has no EN control rows")
        out[st] = Cell(
            sample=rows,
            parity=parity_st[st],
            claims=[c for c in claims if c.source_type == st],
            parity_claims=[c for c in parity_claims if c.source_type == st],
            silver=silver,
            texts=texts,
        )
    return out


def _arm(cell: Cell, sampled, claims, cache: dict) -> L.ArmScore:
    ids = {r.chunk_id for r in sampled}
    return score_arm(
        silver=[f for f in cell.silver if f.chunk_id in ids],
        claims=claims,
        sampled=sampled,
        texts=cell.texts,
        cache=cache,
    )


def _documents(rows) -> dict[str, int]:
    """Documents behind one arm's sampled chunks (review r1 finding 9: the bootstrap unit is the chunk, so the
    reader must see how few documents the chunks come from)."""
    per_doc: dict[str, set[str]] = {}
    for r in rows:
        per_doc.setdefault(r.doc_id, set()).add(r.chunk_id)
    return {
        "documents": len(per_doc),
        "chunks": sum(len(v) for v in per_doc.values()),
        "top_document_chunks": max((len(v) for v in per_doc.values()), default=0),
    }


def _row_documents(rows) -> list[int]:
    """A document ORDINAL (never an id) beside each per-chunk count row, in the count rows' own order (chunk id):
    what a two-stage resample (document, then chunk) of the G-5 simulation needs."""
    doc_of = {r.chunk_id: r.doc_id for r in rows}
    ordinal = {d: i for i, d in enumerate(sorted(set(doc_of.values())))}
    return [ordinal[doc_of[c]] for c in sorted(doc_of)]


def _density(arm: L.ArmScore) -> dict:
    chunks = len(arm.counts)
    silver = arm.lower.n_silver
    return {
        "silver_facts": silver,
        "chunks": chunks,
        "per_chunk": round(silver / chunks, 4) if chunks else 0.0,
    }


def _pooled_sum(parts: list[dict]) -> dict:
    out = {k: sum(p[k] for p in parts) for k in ("silver_facts", "chunks")}
    out["per_chunk"] = round(out["silver_facts"] / out["chunks"], 4) if out["chunks"] else 0.0
    return out


def read(
    cells: dict[str, Cell],
    population: dict[str, int],
    *,
    machine_ok: bool,
    preconditions: dict[str, bool],
    identity: dict,
    recall_only_delta: float | None,
    live_extractor_version: str | None = None,
) -> dict:
    """The whole verdict rule: units, the graded known-bad arms on the same silver, the language verdict.

    ``preconditions`` carries the HAND-stated names only; ``one-extractor-version`` is computed here from
    ``identity`` against the live ``EXTRACTOR_VERSION`` and a hand-stated value for it is refused."""
    typed = sorted(set(preconditions) & set(COMPUTED_PRECONDITIONS))
    if typed:
        raise ValueError(
            f"{typed} is computed from the store identity and cannot be stated by hand"
        )
    identity = validate_identity(identity)
    if live_extractor_version is None:
        from km.claims.prompt import EXTRACTOR_VERSION

        live_extractor_version = EXTRACTOR_VERSION
    version_ok, version_reason = extractor_version_ok(identity, live=live_extractor_version)
    preconditions = {**preconditions, "one-extractor-version": version_ok}
    pre_ok, pre_reason = check_preconditions(preconditions)
    if not version_ok and pre_reason is not None:
        pre_reason = f"{pre_reason} (one-extractor-version: {version_reason})"
    cache: dict = {}
    target = {st: _arm(c, c.sample, c.claims, cache) for st, c in cells.items()}
    control = {st: _arm(c, c.parity, c.parity_claims, cache) for st, c in cells.items()}
    units = unit_verdicts(target, control, recall_only_delta=recall_only_delta)
    known_bad: dict[str, dict] = {}
    for grade in GRADES:
        bad = {}
        for st, c in cells.items():
            s2, c2 = degrade(c.sample, c.claims, grade=grade)
            bad[st] = _arm(c, s2, c2, cache)
        known_bad[grade] = unit_verdicts(bad, control, recall_only_delta=recall_only_delta)["units"]
    # The instrument must FAIL the must-fail grades in every unit that is powered in the reading itself.
    powered = [u for u, v in units["units"].items() if v != "UNDER_POWERED"]
    sees = all(known_bad[g].get(u) == "FAIL" for g in MUST_FAIL_GRADES for u in powered)
    verdict = language_verdict(
        units,
        population,
        machine_ok=machine_ok,
        preconditions_ok=pre_ok,
        precondition_reason=pre_reason,
        instrument_sees_known_bad=sees,
    )
    members = units["residual"]["members"]
    documents: dict[str, dict] = {
        st: {"target": _documents(c.sample), "control": _documents(c.parity)}
        for st, c in sorted(cells.items())
    }
    density: dict[str, dict] = {
        st: {"target": _density(target[st]), "control": _density(control[st])}
        for st in sorted(cells)
    }
    if members:
        documents[RESIDUAL] = {
            "target": _documents([r for st in members for r in cells[st].sample]),
            "control": _documents([r for st in members for r in cells[st].parity]),
        }
        density[RESIDUAL] = {
            arm: _pooled_sum([density[st][arm] for st in members]) for arm in ("target", "control")
        }
    for d in density.values():
        ctl = d["control"]["per_chunk"]
        d["target_over_control"] = round(d["target"]["per_chunk"] / ctl, 4) if ctl else None

    def _reading(a: L.ArmScore) -> dict:
        return {end: dataclasses.asdict(a.end(end)) for end in L.ENDS}

    return {
        "language": "fa",
        "report_only": True,
        "rule_id": RULE_ID,
        "shipped_rule_id": SHIPPED_RULE_ID,
        "view_id": fa_view.VIEW_ID,
        "language_rule_id": LANGUAGE_RULE_ID,
        "rulings": list(L.RULINGS),
        "matcher": L.matcher_record(),
        "delta": L.PARITY_DELTA,
        "recall_only_delta": recall_only_delta,
        "min_cell_n": L.MIN_CELL_N,
        "decisive_n": DECISIVE_N,
        "coverage_floor": COVERAGE_FLOOR,
        "population": dict(sorted(population.items())),
        "machine_ok": machine_ok,
        "preconditions": dict(sorted(preconditions.items())),
        "required_preconditions": list(REQUIRED_PRECONDITIONS),
        "store_identity": identity,
        "live_extractor_version": live_extractor_version,
        # REPORT-ONLY (review r1 findings 9 and 12c): how many documents each arm's chunks come from, the silver
        # facts per chunk of each arm (a thinner target silver makes target recall read HIGH), and the per-chunk
        # count rows with a document ordinal beside each, for the two-stage Farsi-rows simulation of gate G-5.
        "documents": documents,
        "silver_density": density,
        "count_rows": {
            st: {
                "target": [list(r) for r in target[st].counts],
                "control": [list(r) for r in control[st].counts],
            }
            for st in sorted(cells)
        },
        "count_row_documents": {
            st: {"target": _row_documents(c.sample), "control": _row_documents(c.parity)}
            for st, c in sorted(cells.items())
        },
        "readings": {st: _reading(a) for st, a in sorted(target.items())},
        "control": {st: _reading(a) for st, a in sorted(control.items())},
        "cells": units["cells"],
        "residual": units["residual"],
        "units": units["units"],
        "known_bad": known_bad,
        "must_fail_grades": list(MUST_FAIL_GRADES),
        "instrument_sees_known_bad": sees,
        "language_verdict": verdict,
        "would_write": [],
        "wrote_nothing": True,
    }


def machine_leg_ok(paths: list[Path], *, n_run_dirs: int) -> bool:
    """The machine leg of every run directory at 100 % span identity. Exactly one ``machine.json`` per run directory:
    a directory whose machine leg is not shown must not ride on another's (review r1 finding 3)."""
    if len(paths) != n_run_dirs:
        raise SystemExit(
            f"one --machine file per --run-dir: got {len(paths)} machine file(s) for {n_run_dirs} run director(ies)"
        )
    ok = True
    for m in paths:
        rec = json.loads(m.read_text("utf-8"))
        ok = ok and rec.get("halt_reason") is None and rec.get("span_ok") == rec.get("total")
    return ok


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--run-dir", action="append", required=True, type=Path)
    ap.add_argument("--population", required=True, type=Path)
    ap.add_argument("--machine", action="append", default=[], type=Path)
    ap.add_argument("--identity", required=True, type=Path, help="tc_fa_6_identity.py's output")
    ap.add_argument("--precondition", action="append", default=[], metavar="NAME=true|false")
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    cells: dict[str, Cell] = {}
    for d in a.run_dir:
        for st, cell in load_run_dir(d).items():
            if st in cells:
                raise SystemExit(f"cell {st!r} appears in two run directories")
            cells[st] = cell
    population = {str(k): int(v) for k, v in json.loads(a.population.read_text("utf-8")).items()}
    machine_ok = machine_leg_ok(a.machine, n_run_dirs=len(a.run_dir))
    preconditions: dict[str, bool] = {}
    hand = [n for n in REQUIRED_PRECONDITIONS if n not in COMPUTED_PRECONDITIONS]
    for item in a.precondition:
        name, _, val = item.partition("=")
        if val not in ("true", "false"):
            raise SystemExit(f"--precondition {item!r}: want NAME=true|false")
        if name not in hand:
            raise SystemExit(f"--precondition {name!r}: not one of the hand-stated names {hand}")
        preconditions[name] = val == "true"
    identity = json.loads(a.identity.read_text("utf-8"))
    from km.common.lang import spot_check_recall_only_delta

    out = read(
        cells,
        population,
        machine_ok=machine_ok,
        preconditions=preconditions,
        identity=identity,
        recall_only_delta=spot_check_recall_only_delta(),
    )
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(
        json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    lv = out["language_verdict"]
    print(f"TC-FA-6 LANGUAGE VERDICT {lv['verdict']}: {lv['reason']} (units {lv['units']})")
    return 0


if __name__ == "__main__":
    _ = fm  # the matcher module is part of the instrument's identity (matcher_record reads it)
    sys.exit(main())
