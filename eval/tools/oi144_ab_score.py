#!/usr/bin/env python3
"""OI-144 scope-key prompt A/B scorer (plan Task 5).

Consumes the Task-4 driver's JSONL (R runs × 2 arms), the Task-2 counterfactual
instruments and the Task-1 baseline claim export, and renders every §Gates verdict of
``docs/plans/session-16/2026-07-28-oi144-scope-ab-plan.md`` into
``docs/progress/session-16/oi144-ab/scorecard.{json,md}``.

READ-ONLY. No DB writes, no model calls, no network.

Driver record contract (verified against ``oi144-ab/shakedown-v1.jsonl``)
------------------------------------------------------------------------
Three record types share one JSONL:

* ``manifest`` — one per arm-run/doc. Carries ``chunk_id: null``; **skipped entirely** by
  the loader (counting it inflated ``n_chunks`` 5 → 6).
* ``chunk_pass`` — one per chunk per pass. ``json_valid`` / ``truncation`` / ``salvage`` /
  ``json_failures`` / ``budget_overflow`` are **PASS-level counters stamped identically on
  every chunk of that pass** (``pass_level_health: true``), so they are aggregated ONCE per
  ``(doc, pass)`` — summing per record multiplies one truncation by the chunk count (a
  40-chunk pass would read Δ=40 against a +2 ε). ``citation_checks`` is
  ``{raw_claims, grounded, grounding_failures, overlap_dropped, repair_retries,
  pass_citation_fail_rate}``: the counts are chunk-level (CFR is pooled
  ``Σ grounding_failures / Σ raw_claims``), ``pass_citation_fail_rate`` is pass-level and is
  carried as a cross-check.
* ``gfail`` (and any future type) — kept in ``Run.other`` and reported, never counted as
  a pass or a claim source. An unknown type defaulting into the ``chunk_pass`` branch read
  11 pass records where the file has 10.
* ``converged`` — one per chunk, the converged saturation union with ``sighting_passes``.
  **All claim-level metrics** (G2 symmetry, vocabulary compliance, claims-per-chunk, the
  graft input) come from here; pooling ``chunk_pass`` sightings would double-count, because
  claim_id stability across passes is only approximate.

What it computes
----------------
* **Scope-blind claim matching** — ``tension_counterfactual.scope_blind_key`` /
  ``match_keys`` are IMPORTED, never re-implemented, so the scorer and the graft agree by
  construction (a forked key silently re-decides G0/G1; ``match_keys`` is what stops the RU
  hint-vs-surface population from reading as unmatched).
* **B4 metrics, recomputed per run** — per-``(chunk, attribute)`` mixed scoped/unscoped
  rate and key-set disagreement rate (evidence §B4: v1 ≈ 16.6 % / 33.1 % corpus-wide).
* **Vocabulary compliance** against the Task-3 16-key standard list.
* **Graft + counterfactual** — ``graft_scope`` / ``predict_pairs`` reached through the
  injectable :data:`_TC_MODULE` seam so the engine-touching half stays monkeypatchable.
* **Gates G0–G5** with the review-reconciled formulas.

Governing gate definition: **Gates Rev 2** (owner-directed re-derivation, 2026-07-28) — G1
bands + caps, G2 promoted to co-primary with a 1/3 effect-size floor, G0 failure labelled
INSTRUMENT_INVALID. Rev-1 thresholds are gone.

Deviations / interpretations recorded on purpose
------------------------------------------------
1. **G5 threshold.** The plan reads "arm-B total ≤ v1 total + upper bound of the 95 %
   Poisson interval on the v1 count". Read additively that is ≈ 2× the v1 count, which
   makes the gate vacuous. Implemented as the *upper bound itself*
   (``poisson_upper_95(v1_total)``) — i.e. "v1 total + its 95 % Poisson margin".
2. **G0 surviving-doc floor.** The plan says "min 15 Tier-A/B docs surviving" and the
   doc-set has exactly 15 Tier-A/B docs, so the literal rule tolerates zero A/B
   exclusions. Implemented literally but parameterised (``--min-surviving-docs``).
3. **The span rule is OFF by default.** The plan's matcher is the scope-blind key; instr.
   §3.6's ``_range_jaccard >= 0.5`` gate is available as ``--span-jaccard-min``, passed
   through to ``graft_scope`` and recorded in the scorecard, but it is NOT applied unless
   asked for — an arm that re-carves a span would otherwise read as "unmatched" (a G0
   exclusion) rather than "re-scoped".
4. **G3** is a human/advisory audit; the scorer reports ``PENDING`` unless an audit JSON
   is supplied.
6. **E4 on G1 (Rev 2).** Rev 2 folds "cross-arm separation > within-arm spread" into G1's
   metric line without saying what a miss costs. A miss means the arms are statistically
   indistinguishable, so a "GO" label is unsupportable — implemented as a CAP to
   CONDITIONAL (owner sees the per-family table), never as a silent pass and never as an
   upgrade of a NO-GO fraction.
7. **A G2 metric whose v1 basis is 0 is NOT-MEASURABLE**, not a free pass: it is excluded
   from gating and reported; if BOTH metrics are unmeasurable the gate reports
   NOT-MEASURABLE and the ship rule ("G2 improves") cannot be satisfied.
5. **Unhiding is auto-annotated as a SUPERSET** — every v1-``incomparable`` → arm-minting
   transition is annotated, which cannot distinguish "synonym keys collapsed, genuine
   tension surfaced" from "the arm dropped a legitimately discriminating key". The pair
   list is emitted for human audit; the count is subtracted from the G5 burden.

Usage
-----
    python eval/tools/oi144_ab_score.py \
        --runs docs/progress/session-16/oi144-ab/runs-*.jsonl \
        --cf-baseline docs/progress/session-16/oi144-ab/cf-baseline.json \
        --baseline-claims docs/progress/session-16/smoke-baselines-abset.json.gz \
        --tiers docs/progress/session-16/oi144-ab/tiers.json \
        --out-dir docs/progress/session-16/oi144-ab
"""

# OI-487 EXACT-KEY (session 108): span_value_matched requires casefold-equal value_raw across two extraction runs (eval E14);
# the OI-144 NO-GO was read through it; spot-re-read before citing it again.
# Register: eval/OI487-EXACT-KEY-REGISTER.txt row(s) E14c. OI-487 EXACT-KEY end

from __future__ import annotations

import argparse
import gzip
import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from km.claims.compare import scope_compatibility
from km.claims.extract import _range_jaccard

_TOOLS_DIR = str(Path(__file__).resolve().parent)
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

# The claim-identity contract is OWNED by ``km.claims.scope_vote`` (session 27 — lifted
# from tension_counterfactual so the shipped extract-side vote and the offline scorer use
# the SAME object; instr. §3.6 semantics unchanged): ``scope_blind_key`` = the shipped
# ``_proxy_key`` minus ``canonical_scope``, entity casefolded, with entity_id /
# attribute_id fallbacks. ``match_keys`` (still tension_counterfactual's) expands the
# attribute-token variants (hint / surface / canonical_name) that let a driver-staged arm
# claim match an abset baseline row. Importing both is the only way the scorer's local
# matching and the graft's matching can agree.
from tension_counterfactual import match_keys  # noqa: E402

from km.claims.scope_vote import scope_blind_key  # noqa: E402

__all__ = [
    "scope_blind_key",
    "match_keys",
    "spans_match",
    "load_runs",
    "score",
    "write_scorecard",
    "main",
]

# --------------------------------------------------------------------------------------
# constants
# --------------------------------------------------------------------------------------

#: Task-3 rule 2 — the standard scope-key vocabulary (16 keys, order = specificity).
STANDARD_SCOPE_KEYS: tuple[str, ...] = (
    "condition",
    "location",
    "date",
    "year",
    "period",
    "event",
    "source",
    "algorithm",
    "model",
    "example",
    "age_group",
    "dose",
    "vaccination_history",
    "mode",
    "phase",
    "level",
)

#: instr. §3.6's OPTIONAL span-agreement rule. Not applied unless ``--span-jaccard-min``.
SPAN_JACCARD_MIN = 0.5

#: G4 per-metric epsilon floors (review M1: SD == 0 under constrained decoding must not
#: auto-fail). ``("rel", x)`` = x × the v1 mean; a bare float is absolute.
EPSILON: dict[str, float | tuple[str, float]] = {
    "json_validity": 0.01,
    "citation_fail_rate": 0.02,
    "claims_per_chunk": ("rel", 0.10),
    "truncation": 2.0,
    "salvage": 2.0,
}

#: G4 guard metrics, in report order.
GUARD_METRICS: tuple[str, ...] = (
    "json_validity",
    "citation_fail_rate",
    "claims_per_chunk",
    "truncation",
    "salvage",
)

#: G4 band POLARITY per metric (OI-206 defect 2). The band was direction-blind
#: (``|Δ| > max(2·SD, ε)``), so a large IMPROVEMENT read FAIL — the recorded session-28 A1
#: Tier-H rows truncation Δ−5.33 and salvage Δ−17.33 were both improvements listed as
#: regressions. Each metric now declares which direction is a regression:
#:
#: * ``json_validity`` — the fraction of responses that parsed. Higher is strictly better
#:   and it is floor-gated at 0.98; a rise cannot be a regression. ONE-SIDED.
#: * ``citation_fail_rate`` — the fraction of claims whose quote does not locate in canon.
#:   Higher is strictly worse (invariant 1, and it is floor-gated at 0.18); a fall is a
#:   grounding improvement. ONE-SIDED.
#: * ``claims_per_chunk`` — extraction YIELD. Drift in EITHER direction signals a changed
#:   extraction contract: a rise is over-extraction/fragmentation, a fall is recall loss.
#:   Neither is creditable as an improvement without gold. TWO-SIDED (kept).
#: * ``truncation`` — count of responses cut off at the decode cap. Higher is worse; fewer
#:   truncations is the decode-health win the retune targets. ONE-SIDED.
#: * ``salvage`` — count of responses needing JSON repair. Higher is worse; fewer repairs
#:   means the constrained decoder emitted well-formed output. ONE-SIDED.
METRIC_POLARITY: dict[str, str] = {
    "json_validity": "higher_is_better",
    "citation_fail_rate": "lower_is_better",
    "claims_per_chunk": "two_sided",
    "truncation": "lower_is_better",
    "salvage": "lower_is_better",
}

#: Deployed absolute floors (PRIMARY in G4) — km.toml gate_json_validity_min /
#: gate_citation_fail_max.
FLOOR_JSON_VALIDITY_MIN = 0.98
FLOOR_CITATION_FAIL_MAX = 0.18

#: G4 GOST gold band (SP1-P0's band width; its Spark-era absolutes are NOT compared).
GOLD_BAND = 0.05

#: Tiers whose metrics enter a gated pool. Tier B is `--only-chunks` pole±2 (3 docs) —
#: reported, NEVER pooled and never gated (plan §Gates G2/G4).
GATED_TIERS: tuple[str, ...] = ("A", "C")

#: The governing gate definition this scorer implements.
GATES_REVISION = "Gates Rev 2 (owner-directed re-derivation, 2026-07-28)"

#: G1 Rev-2 bands on the EFFECTIVE class-(a) row count.
G1_GO_BAND = 0.62
G1_CONDITIONAL_BAND = 0.41

#: G2 Rev-2 effect-size floor on the mean across replicates (halving is the reported TARGET).
G2_REQUIRED_REDUCTION = 1.0 / 3.0

#: G0 Rev-2: min surviving Tier-A/B docs (was 15 = zero tolerance on a 15-doc set).
G0_MIN_SURVIVING_DOCS = 13

#: G0 per-doc exclusion, CONTROL-RELATIVE (owner re-derivation 2026-07-29): a doc is excluded
#: when its arm-graft match falls below this fraction of its OWN v1<->v1 replicate control.
#: The absolute 0.7 is RETIRED — the identical-arm control mean is 0.598 (max 0.774) on this
#: substrate, so 0.7 excluded all 20 docs and could never be satisfied.
G0_CONTROL_RATIO_MIN = 0.75

#: Below this the control itself carries no signal (tiny docs): such docs are reported
#: control-degenerate and are NOT excluded on match — pole coverage still guards them.
G0_CONTROL_DEGENERATE_BELOW = 0.20

#: G0 pole coverage: minimum class-(a) rows that must be pole-scoreable, so a pathological
#: graft cannot pass on the reproduction band alone.
G0_MIN_POLE_SCOREABLE = 20

#: A row is pole-scoreable when BOTH poles matched an arm claim in >= this many replicates.
POLE_COVERAGE_MAJORITY = 2

MATCH_PRIMITIVE_BASIS = (
    "pole/doc match = token-key OR span+value_raw+polarity (measured re-derivation "
    "2026-07-29: value_norm NULL on 70% of baseline claims and pass-unstable on quantities; "
    "span+value_raw recovers 28/29 pole coverage; all 109 prior misses were value_norm "
    "jitter — no missing chunk, span or polarity. The ONE residual voided row (50b93789) is "
    "a matcher-side value-boundary truncation, not an extraction miss: the pole reads "
    "'3 weeks' where the arm emits '3 weeks after 2025-2026 Dose 1'. It is conservatively "
    "voided; prefix-containment is deliberately NOT adopted (it would match '3 weeks' to any "
    "longer string starting with it)"
)

#: Known arbitration caveat, owned by tension_counterfactual's 1-to-many rule: of 168
#: matched pole-replicates, 145 had 2-5 arm claims satisfying span+value_raw+polarity. The
#: primitive is decisive for "can the graft SEE this pole", not for "whose scope to graft".
GRAFT_AMBIGUITY_CAVEAT = (
    "145 of 168 matched pole-replicates had 2-5 candidate arm claims under "
    "span+value_raw+polarity; picking among them is the graft's 1-to-many rule "
    "(tension_counterfactual), which is UNCHANGED here. Related bound: 14 of 38 pole "
    "value_raws are BARE NUMERALS, so a same-span arm claim carrying the same numeral for a "
    "different quantity can over-credit COVERAGE (never the graft, which keeps the token "
    "key) — the over-credit is bounded by those 14 poles and is why coverage is a validity "
    "check, not a clearance claim"
)

G0_RULE_BASIS = (
    "Rev 2.1 final (owner, 2026-07-29): gates = band + pole coverage; per-doc "
    "control-relative match demoted to diagnostic — row-level validity is measured "
    "directly, and doc-level match voided rows that pole coverage proved measurable "
    "(CDC 0.690 vs 2/2 covered)"
)

#: Evidence §E1: the 4 COVID rows whose governing age heading is in NO pole chunk. A
#: "clearance" there is a hallucinated age band on clinical dosing until an audit proves
#: derivability, so they are excluded from the GO numerator unless attested.
E1_COVID_ROW_PREFIXES: tuple[str, ...] = ("c6b9b3ca", "bc9da378", "567fb579", "de9c7089")

#: Report-only cost attention threshold (never a gate) — instr./Rev-2 preamble.
WALL_CLOCK_ATTENTION_RATIO = 1.25

#: R = 3 replicates per arm (instr. §5.3). Anything else is scoreable but loud.
EXPECTED_REPLICATES = 3

DEFAULT_OUT_DIR = Path("docs/progress/session-16/oi144-ab")

#: Lazily-bound ``eval/tools/tension_counterfactual`` module for the two engine-touching
#: entry points (``graft_scope`` / ``predict_pairs``). Tests monkeypatch this attribute.
_TC_MODULE: Any | None = None


def _load_tc() -> Any:
    global _TC_MODULE
    if _TC_MODULE is None:
        import tension_counterfactual  # noqa: PLC0415

        _TC_MODULE = tension_counterfactual
    return _TC_MODULE


# --------------------------------------------------------------------------------------
# claim helpers
# --------------------------------------------------------------------------------------
def _attr_token(c: Mapping) -> str | None:
    """The ``_proxy_key`` attribute token — hint when it resolved, else the surface."""
    hint = c.get("attribute_hint")
    if hint and hint != "new":
        return hint
    return c.get("attribute_surface")


def spans_match(a: Mapping, b: Mapping, minimum: float = SPAN_JACCARD_MIN) -> bool:
    """Same chunk AND character-range Jaccard >= ``minimum`` (instr. §3.6's optional gate).

    NOT applied by the scorer unless ``--span-jaccard-min`` is passed — see deviation 3.
    """
    if a.get("chunk_id") != b.get("chunk_id"):
        return False
    ja = _range_jaccard(
        (int(a.get("char_start") or 0), int(a.get("char_end") or 0)),
        (int(b.get("char_start") or 0), int(b.get("char_end") or 0)),
    )
    return ja >= minimum


def _scope_of(c: Mapping) -> dict:
    s = c.get("scope")
    return s if isinstance(s, dict) else {}


# --------------------------------------------------------------------------------------
# run loading
# --------------------------------------------------------------------------------------
@dataclass
class Run:
    """One arm-run: every driver record sharing ``(arm, run_tag)``.

    ``records`` holds ``chunk_pass`` rows (pass-level stats ONLY); ``claims_by_doc`` is
    built from ``converged`` rows (the converged union) — see the module docstring.
    """

    arm: str
    run_tag: str
    prompt_shas: set[str] = field(default_factory=set)
    records: list[dict] = field(default_factory=list)
    converged: list[dict] = field(default_factory=list)
    manifests: list[dict] = field(default_factory=list)
    #: any OTHER record type the driver emits (e.g. ``gfail`` grounding-failure rows),
    #: kept and reported but NEVER treated as a pass record — an unknown type falling
    #: through to the ``chunk_pass`` branch silently inflated the pass count.
    other: dict[str, list[dict]] = field(default_factory=lambda: defaultdict(list))
    claims_by_doc: dict[str, list[dict]] = field(default_factory=lambda: defaultdict(list))
    chunks_by_doc: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    claims_source: str = "converged"

    @property
    def key(self) -> tuple[str, str]:
        return (self.arm, self.run_tag)

    @property
    def docs(self) -> set[str]:
        return {r.get("doc_id") for r in self.records} | {r.get("doc_id") for r in self.converged}


def _open_text(path: Path):
    if str(path).endswith(".gz"):
        return gzip.open(path, "rt", encoding="utf-8")
    return open(path, encoding="utf-8")


def load_runs(paths: Iterable[Path | str]) -> list[Run]:
    """Load driver JSONL into per-``(arm, run_tag)`` runs.

    ``manifest`` records are SKIPPED (they carry ``chunk_id: null`` and would inflate the
    chunk count). Claims come from ``converged`` records; a run with no ``converged``
    records falls back to the ``chunk_pass`` union and records that in ``claims_source``.
    """
    runs: dict[tuple[str, str], Run] = {}
    fallback: dict[tuple[str, str], dict[str, dict]] = defaultdict(dict)

    for p in paths:
        with _open_text(Path(p)) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                kind = rec.get("record") or "chunk_pass"
                key = (rec.get("arm"), rec.get("run_tag"))
                run = runs.get(key)
                if run is None:
                    run = runs[key] = Run(arm=key[0], run_tag=key[1])
                if rec.get("prompt_sha"):
                    run.prompt_shas.add(rec["prompt_sha"])
                if kind == "manifest":
                    run.manifests.append(rec)
                    continue
                if kind not in ("chunk_pass", "converged"):
                    # e.g. ``gfail`` — real, but not a pass and not a claim source.
                    run.other[kind].append(rec)
                    continue
                doc, chunk = rec.get("doc_id"), rec.get("chunk_id")
                if chunk is not None:
                    run.chunks_by_doc[doc].add(chunk)
                if kind == "converged":
                    run.converged.append(rec)
                    continue
                run.records.append(rec)
                for raw in rec.get("claims") or []:
                    c = dict(raw)
                    c.setdefault("doc_id", doc)
                    c.setdefault("chunk_id", chunk)
                    cid = str(c.get("claim_id") or (chunk, c.get("char_start")))
                    fallback[key].setdefault(cid, c)

    for key, run in runs.items():
        if run.converged:
            seen: set[str] = set()
            for rec in run.converged:
                for raw in rec.get("claims") or []:
                    c = dict(raw)
                    c.setdefault("doc_id", rec.get("doc_id"))
                    c.setdefault("chunk_id", rec.get("chunk_id"))
                    cid = str(c.get("claim_id") or (c.get("chunk_id"), c.get("char_start")))
                    if cid not in seen:
                        seen.add(cid)
                        run.claims_by_doc[c["doc_id"]].append(c)
        else:
            run.claims_source = "chunk_pass_fallback"
            for c in fallback[key].values():
                run.claims_by_doc[c["doc_id"]].append(c)
    return sorted(runs.values(), key=lambda r: (r.arm, r.run_tag))


# --------------------------------------------------------------------------------------
# per-run metrics
# --------------------------------------------------------------------------------------
def scope_emission_rate(claims: Sequence[Mapping]) -> float:
    if not claims:
        return 0.0
    return sum(1 for c in claims if _scope_of(c)) / len(claims)


def symmetry_metrics(claims: Sequence[Mapping]) -> dict:
    """B4 recomputed: within-``(chunk, attribute)`` mixed rate + key-set disagreement.

    * ``mixed_rate`` = groups (n >= 2) where some but not all claims carry a scope
      / groups (n >= 2)                                     — v1 corpus basis 16.6 %.
    * ``keyset_disagreement_rate`` = groups with >= 2 SCOPED claims whose scope KEY SETS
      differ / groups with >= 2 scoped claims               — v1 corpus basis 33.1 %.
    """
    groups: dict[tuple, list[Mapping]] = defaultdict(list)
    for c in claims:
        groups[(c.get("chunk_id"), _attr_token(c))].append(c)
    n_groups = mixed = scoped_groups = disagree = 0
    for members in groups.values():
        if len(members) < 2:
            continue
        n_groups += 1
        scoped = [c for c in members if _scope_of(c)]
        if 0 < len(scoped) < len(members):
            mixed += 1
        if len(scoped) >= 2:
            scoped_groups += 1
            if len({frozenset(_scope_of(c)) for c in scoped}) > 1:
                disagree += 1
    return {
        "groups": n_groups,
        "mixed_groups": mixed,
        "mixed_rate": (mixed / n_groups) if n_groups else 0.0,
        "scoped_groups": scoped_groups,
        "keyset_disagreement_groups": disagree,
        "keyset_disagreement_rate": (disagree / scoped_groups) if scoped_groups else 0.0,
    }


def vocabulary_compliance(
    claims: Sequence[Mapping], standard: Iterable[str] = STANDARD_SCOPE_KEYS
) -> dict:
    """Fraction of EMITTED scope keys (occurrence-weighted) that are in the standard list."""
    std = set(standard)
    emitted = compliant = 0
    offending: Counter = Counter()
    for c in claims:
        for k in _scope_of(c):
            emitted += 1
            if k in std:
                compliant += 1
            else:
                offending[k] += 1
    return {
        "keys_emitted": emitted,
        "keys_compliant": compliant,
        "rate": (compliant / emitted) if emitted else 1.0,
        "offending_keys": dict(offending),
    }


def _as_float(v: Any, default: float = 0.0) -> float:
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _citation_counts(rec: Mapping) -> tuple[float, float]:
    """``(checked, failed)`` from the driver's ``citation_checks``.

    PRIMARY shape (the real driver): ``raw_claims`` / ``grounding_failures`` — the CFR the
    deployed ``gate_c`` computes. Probing only ``checked``/``failed`` made every real record
    read CFR 0.0, silently neutralising the G4 CFR guard. The legacy ``checked``/``failed``,
    list and bare-rate shapes are still accepted.
    """
    cc = rec.get("citation_checks")
    if cc is None:
        return (0.0, 0.0)
    if isinstance(cc, Mapping):
        if "raw_claims" in cc or "grounding_failures" in cc:
            return (_as_float(cc.get("raw_claims", 0)), _as_float(cc.get("grounding_failures", 0)))
        if "checked" in cc or "total" in cc or "n" in cc:
            return (
                _as_float(cc.get("checked", cc.get("total", cc.get("n", 0)))),
                _as_float(cc.get("failed", cc.get("fail", cc.get("failures", 0)))),
            )
        if "rate" in cc:
            return (1.0, _as_float(cc["rate"]))
        return (0.0, 0.0)
    if isinstance(cc, list | tuple):
        checked = float(len(cc))
        failed = 0.0
        for item in cc:
            ok = item.get("ok", item.get("grounded", True)) if isinstance(item, Mapping) else item
            if not ok:
                failed += 1.0
        return (checked, failed)
    return (1.0, _as_float(cc))


def _health_rows(recs: Sequence[Mapping]) -> list[Mapping]:
    """Pass-level health counters, de-replicated.

    ``pass_level_health: true`` means ``json_valid`` / ``truncation`` / ``salvage`` are
    stamped identically on EVERY chunk record of that pass, so those records collapse to
    one row per ``(doc, pass)``. Without this, one truncation in a 40-chunk pass reads as
    Δ=40 against a +2 ε — the guard would fire on arithmetic, not on a regression.
    """
    by_key: dict[tuple, Mapping] = {}
    for r in recs:
        k = (
            (r.get("doc_id"), r.get("pass"))
            if r.get("pass_level_health")
            else (r.get("doc_id"), r.get("pass"), r.get("chunk_id"))
        )
        by_key.setdefault(k, r)
    return list(by_key.values())


def _guard_stats(run: Run, docs: Sequence[str]) -> dict:
    """Guard metrics pooled over ``docs`` for one run."""
    docset = set(docs)
    recs = [r for r in run.records if r.get("doc_id") in docset]
    health = _health_rows(recs)
    jv = [
        _as_float(r.get("json_valid", 1.0), 1.0) for r in health if r.get("json_valid") is not None
    ]
    trunc = sum(_as_float(r.get("truncation", 0)) for r in health)
    salv = sum(_as_float(r.get("salvage", 0)) for r in health)
    checked = failed = 0.0
    for r in recs:  # citation counts are CHUNK-level — pool over every record
        c, f = _citation_counts(r)
        checked += c
        failed += f
    pass_cfrs = [
        _as_float(r["citation_checks"]["pass_citation_fail_rate"])
        for r in health
        if isinstance(r.get("citation_checks"), Mapping)
        and r["citation_checks"].get("pass_citation_fail_rate") is not None
    ]
    n_chunks = sum(len(run.chunks_by_doc.get(d, ())) for d in docset)
    keys = {
        (c.get("chunk_id"), scope_blind_key(c))
        for d in docset
        for c in run.claims_by_doc.get(d, ())
    }
    return {
        "json_validity": (sum(jv) / len(jv)) if jv else 1.0,
        "citation_fail_rate": (failed / checked) if checked else 0.0,
        "pass_citation_fail_rate": _mean(pass_cfrs),
        "claims_per_chunk": (len(keys) / n_chunks) if n_chunks else 0.0,
        "truncation": trunc,
        "salvage": salv,
        "n_chunks": n_chunks,
        "n_passes": len(health),
        "n_records": len(recs),
    }


def _tier_stats(run: Run, docs: Sequence[str]) -> dict:
    claims = [c for d in docs for c in run.claims_by_doc.get(d, ())]
    out = _guard_stats(run, docs)
    out.update(symmetry_metrics(claims))
    out["scope_emission_rate"] = scope_emission_rate(claims)
    out["vocabulary_compliance"] = vocabulary_compliance(claims)["rate"]
    out["n_docs"] = len(docs)
    out["n_claims"] = len(claims)
    return out


# --------------------------------------------------------------------------------------
# statistics
# --------------------------------------------------------------------------------------
def _group_by(items: Iterable, key: Callable) -> dict:
    out: dict = defaultdict(list)
    for it in items:
        out[key(it)].append(it)
    return dict(out)


def _mean(xs: Sequence[float]) -> float:
    return statistics.fmean(xs) if xs else 0.0


def _sd(xs: Sequence[float]) -> float:
    return statistics.stdev(xs) if len(xs) >= 2 else 0.0


def _mean_pairwise_abs(xs: Sequence[float]) -> float:
    return _mean([abs(a - b) for i, a in enumerate(xs) for b in xs[i + 1 :]])


def _mean_cross_abs(a: Sequence[float], b: Sequence[float]) -> float:
    return _mean([abs(x - y) for x in a for y in b])


def epsilon_for(metric: str, v1_mean: float) -> float:
    eps = EPSILON.get(metric, 0.0)
    if isinstance(eps, tuple):
        kind, value = eps
        return abs(v1_mean) * value if kind == "rel" else float(value)
    return float(eps)


def polarity_for(metric: str) -> str:
    """Declared band polarity, defaulting to the conservative two-sided reading."""
    return METRIC_POLARITY.get(metric, "two_sided")


def _is_worse_direction(metric: str, delta: float) -> bool:
    """Is a delta of this SIGN a regression for this metric? (OI-206 defect 2)"""
    polarity = polarity_for(metric)
    if polarity == "lower_is_better":
        return delta > 0
    if polarity == "higher_is_better":
        return delta < 0
    return delta != 0  # two_sided: drift either way is suspect


def compare_metric(metric: str, v1_values: Sequence[float], arm_values: Sequence[float]) -> dict:
    """G4 rule: the band is ``|Δmean| > max(2·SD_v1, ε_m)``, applied ONE-SIDED per the
    metric's declared :data:`METRIC_POLARITY`.

    A delta that leaves the band in the metric's IMPROVEMENT direction reads ``IMPROVED``,
    not ``FAIL`` (OI-206 defect 2 — the direction-blind band listed A1's truncation −5.33
    and salvage −17.33 as regressions). ``exceeds_band`` carries the pre-OI-206 magnitude
    test unchanged, so the raw signal stays visible either way.

    ``SD_v1 == 0`` (constrained decoding pins json_validity at 1.0 across replicates) must
    NOT auto-fail on a rounding-scale delta — the ε floor is what prevents that (review M1).
    """
    v1 = [float(x) for x in v1_values]
    arm = [float(x) for x in arm_values]
    m_v1, m_arm = _mean(v1), _mean(arm)
    sd = _sd(v1)
    eps = epsilon_for(metric, m_v1)
    threshold = max(2.0 * sd, eps)
    delta = m_arm - m_v1
    exceeds = abs(delta) > threshold
    worse = _is_worse_direction(metric, delta)
    if exceeds:
        verdict = "FAIL" if worse else "IMPROVED"
    else:
        verdict = "PASS"
    return {
        "metric": metric,
        "v1_values": v1,
        "arm_values": arm,
        "v1_mean": m_v1,
        "arm_mean": m_arm,
        "delta": delta,
        "sd_v1": sd,
        "epsilon": eps,
        "threshold": threshold,
        "polarity": polarity_for(metric),
        "direction": "up" if delta > 0 else ("down" if delta < 0 else "flat"),
        "exceeds_band": exceeds,
        "worse_direction": worse,
        "verdict": verdict,
    }


def _poisson_cdf(k: int, lam: float) -> float:
    if lam <= 0:
        return 1.0
    terms = (math.exp(-lam + i * math.log(lam) - math.lgamma(i + 1)) for i in range(k + 1))
    return min(1.0, sum(terms))


def poisson_upper_95(k: int, confidence: float = 0.95) -> float:
    """Exact (Garwood / chi-square) upper limit of the two-sided Poisson interval.

    ``upper = 0.5 * chi2_{1-α/2}(2k+2)``, equivalently the λ whose Poisson CDF at ``k``
    equals ``α/2``. Solved by bisection so no SciPy dependency is introduced (this box has
    none). At n=29 the counting noise is real — instr. §5.4 requires an interval on every
    count, not a bare percentage.
    """
    alpha = (1.0 - confidence) / 2.0
    lo = float(k)
    hi = float(k) + 10.0 * math.sqrt(k + 1.0) + 20.0
    while _poisson_cdf(k, hi) > alpha:
        hi *= 2.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if _poisson_cdf(k, mid) > alpha:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


# --------------------------------------------------------------------------------------
# graft + counterfactual adapters
# --------------------------------------------------------------------------------------
_REPORT_FIELDS = (
    "baseline_total",
    "arm_total",
    "matched",
    "unmatched",
    "one_to_many",
    "arm_unmatched",
    "scope_changed",
)


def _report_get(report: Any, name: str, default=0):
    if report is None:
        return default
    if isinstance(report, Mapping):
        return report.get(name, default)
    return getattr(report, name, default)


def _v_get(v: Any, name: str, default=None):
    if isinstance(v, Mapping):
        return v.get(name, default)
    return getattr(v, name, default)


def graft(
    baseline_claims: Sequence[Mapping],
    arm_claims: Sequence[Mapping],
    *,
    tc: Any | None = None,
    key_fn: Callable[[Mapping], Any] = scope_blind_key,
    span_jaccard_min: float | None = None,
) -> tuple[list[dict], dict]:
    """Call ``graft_scope`` and normalise its return into ``(claims, report)``.

    The real return is :class:`tension_counterfactual.GraftedClaims` — a ``list`` SUBCLASS
    carrying ``.report`` (a ``GraftReport`` dataclass), so ``hasattr(res, "report")`` is the
    detection that matters; a ``(claims, report)`` tuple and a bare list are also accepted
    (the bare list has its match numbers recomputed here over ``match_keys`` and is flagged
    ``recomputed``).
    """
    tc = tc or _load_tc()
    kwargs = {} if span_jaccard_min is None else {"span_jaccard_min": span_jaccard_min}
    res = tc.graft_scope(list(baseline_claims), list(arm_claims), key_fn, **kwargs)

    report: Any = None
    if isinstance(res, tuple) and len(res) == 2:
        claims, report = res
    elif hasattr(res, "report"):
        claims, report = list(res), res.report
    elif hasattr(res, "claims"):
        claims, report = res.claims, getattr(res, "graft_report", None)
    else:
        claims = res
    claims = [dict(c) for c in claims]

    if report is None:
        arm_keys = {k for a in arm_claims for k in match_keys(dict(a), key_fn)}
        matched = sum(
            1 for b in baseline_claims if any(k in arm_keys for k in match_keys(dict(b), key_fn))
        )
        report = {
            "baseline_total": len(baseline_claims),
            "arm_total": len(arm_claims),
            "matched": matched,
            "unmatched": len(baseline_claims) - matched,
            "one_to_many": 0,
            "arm_unmatched": 0,
            "scope_changed": 0,
            "recomputed": True,
        }

    norm = {f: int(_report_get(report, f, 0)) for f in _REPORT_FIELDS}
    norm["recomputed"] = bool(_report_get(report, "recomputed", False))
    if not norm["baseline_total"]:
        norm["baseline_total"] = len(baseline_claims)
    rate = _report_get(report, "match_rate", None)
    norm["match_rate"] = (
        float(rate)
        if rate is not None
        else (norm["matched"] / norm["baseline_total"] if norm["baseline_total"] else 0.0)
    )
    return claims, norm


def predict(claims: Sequence[Mapping], config: Mapping, *, tc: Any | None = None) -> list:
    tc = tc or _load_tc()
    return list(tc.predict_pairs(list(claims), dict(config)))


def _pair_key(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


def _pair_states(verdicts: Sequence[Any], grafted: Mapping[str, Mapping]) -> dict:
    """Index one run's verdicts by unordered pair, annotating the scope-compatibility class
    the tension was routed on (``incomparable`` = key-driven, ``incompatible`` =
    value-driven), recomputed from the GRAFTED scopes with the shipped
    :func:`scope_compatibility` rather than parsed out of a free-text reason."""
    out: dict[tuple[str, str], dict] = {}
    for v in verdicts:
        a, b = _v_get(v, "claim_a_id"), _v_get(v, "claim_b_id")
        if a is None or b is None:
            continue
        ca, cb = grafted.get(a), grafted.get(b)
        if ca is not None and cb is not None:
            compat = scope_compatibility(_scope_of(ca), _scope_of(cb))
        else:
            reason = (_v_get(v, "reason") or "").lower()
            compat = (
                "incomparable"
                if "incomparable" in reason
                else "incompatible"
                if "incompatible" in reason
                else "unknown"
            )
        out[_pair_key(a, b)] = {
            "mints": bool(_v_get(v, "would_mint", False)),
            "ttype": _v_get(v, "ttype"),
            "compat": compat,
            "reason": _v_get(v, "reason"),
        }
    return out


def _majority(per_run: Sequence[Mapping], n_runs: int) -> dict:
    """Majority consensus over R replicates for one pair (R=3 → 2 of 3)."""
    need = n_runs // 2 + 1
    minting = [s for s in per_run if s.get("mints")]
    ttypes = Counter(s.get("ttype") for s in minting)
    compats = Counter(s.get("compat") for s in per_run)
    top_ttype, top_n = (ttypes.most_common(1) or [(None, 0)])[0]
    return {
        "mints": len(minting) >= need,
        "ttype": top_ttype if len(minting) >= need else None,
        "hard_runs": sum(1 for s in minting if s.get("ttype") == "hard"),
        "ttype_runs": top_n,
        "compat": (compats.most_common(1) or [("unknown", 0)])[0][0],
        "runs": len(per_run),
        "majority_needed": need,
    }


UNHIDING_NOTE = (
    "auto-annotated SUPERSET: every v1-incomparable → arm-minting transition is counted. "
    "The heuristic cannot distinguish 'synonym keys collapsed and a genuine tension "
    "surfaced' (the fix working) from 'the arm dropped a legitimately discriminating key' "
    "— the pair list is emitted for human audit."
)


def unhidden_pairs(v1_pairs: Mapping[tuple, Mapping], arm_pairs: Mapping[tuple, Mapping]) -> list:
    """Review-minor "unhiding" annotation — see :data:`UNHIDING_NOTE`."""
    out = []
    for pk, v1 in v1_pairs.items():
        if not (v1.get("ttype") == "scope_mismatch" and v1.get("compat") == "incomparable"):
            continue
        arm = arm_pairs.get(pk)
        if arm and arm.get("mints") and arm.get("ttype") != "scope_mismatch":
            out.append(pk)
    return sorted(out)


ARTIFACT_TTYPES = ("hard", "scope_mismatch", "requirement_gap")


def burden(pairs: Mapping[tuple, Mapping]) -> dict:
    """Total artifact-tension burden from a majority-consensus pair map (G5)."""
    counts: Counter = Counter()
    key_driven = value_driven = 0
    for st in pairs.values():
        if not st.get("mints"):
            continue
        t = st.get("ttype")
        if t not in ARTIFACT_TTYPES:
            continue
        counts[t] += 1
        if t == "scope_mismatch":
            if st.get("compat") == "incomparable":
                key_driven += 1
            elif st.get("compat") == "incompatible":
                value_driven += 1
    return {
        "total": sum(counts[t] for t in ARTIFACT_TTYPES),
        "hard": counts["hard"],
        "scope_mismatch": counts["scope_mismatch"],
        "requirement_gap": counts["requirement_gap"],
        "key_driven": key_driven,
        "value_driven": value_driven,
    }


# --------------------------------------------------------------------------------------
# gates
# --------------------------------------------------------------------------------------
def gate_g0(
    *,
    per_doc_match: Mapping[str, float],
    doc_tiers: Mapping[str, str],
    v1_hard_counts: Sequence[int],
    n_rows: int,
    voided_rows: Sequence[Mapping],
    surviving_ab_docs: int,
    per_doc_control: Mapping[str, float] | None = None,
    per_doc_ratio: Mapping[str, float | None] | None = None,
    excluded_docs: Sequence[str] = (),
    degenerate_docs: Sequence[str] = (),
    docs_below_control_ratio: Sequence[str] = (),
    pole_scoreable_rows: int | None = None,
    min_pole_scoreable: int = G0_MIN_POLE_SCOREABLE,
    min_surviving_docs: int = G0_MIN_SURVIVING_DOCS,
    band: tuple[float, float] = (0.7, 1.3),
    control_ratio_min: float = G0_CONTROL_RATIO_MIN,
    control_degenerate_below: float = G0_CONTROL_DEGENERATE_BELOW,
    unknown_doc_rows: Sequence[Mapping] = (),
) -> dict:
    """G0 validity — **control-relative + pole coverage** (owner re-derivation 2026-07-29).

    Three independent sub-checks, ALL required:

    1. **Reproduction band** — v1-grafted class-(a) census within ``[0.7, 1.3] × n`` on a
       majority of the replicates. Counted over every readable row, never over the survivors
       (coupling the two would let an exclusion sweep collapse the census to zero).
    2. **Pole coverage** — at least ``min_pole_scoreable`` class-(a) rows (the CLI floor is
       ``max(20, --min-pole-scoreable)``) must have BOTH poles matched in a majority of
       replicates, so a pathological graft cannot pass on the band alone.

    The **per-doc control-relative match is a DIAGNOSTIC** (Rev 2.1): reported in full —
    graft, own v1↔v1 control, ratio, the 0.75 reference line, the control-degenerate list —
    but it excludes nothing and gates nothing, and ``min_surviving_docs`` is retired as a
    gate (the count survives as a reported number). It voided rows that pole coverage proved
    measurable, so row-level validity is now measured directly.

    Rows are voided ONLY by pole coverage (``voided_rows`` carries a ``void_reason``); a
    class-(a) row pointing at a doc outside the scored set is an input defect that fails the
    gate loudly.
    """
    excluded = sorted(excluded_docs)
    lo, hi = band[0] * n_rows, band[1] * n_rows
    in_band = sum(1 for c in v1_hard_counts if lo <= c <= hi)
    need = len(v1_hard_counts) // 2 + 1 if v1_hard_counts else 1
    failures = []
    if unknown_doc_rows:
        failures.append(
            f"{len(unknown_doc_rows)} class-(a) row(s) reference a doc absent from the scored "
            "set (never scoreable, NOT counted as cleared): "
            + ", ".join(f"{r.get('row_id')}@{r.get('doc_id')}" for r in unknown_doc_rows)
        )
    if in_band < need:
        failures.append(
            f"v1 graft reproduced the class-(a) census in only {in_band}/{len(v1_hard_counts)} "
            f"repeats (need {need}, band [{lo:.1f}, {hi:.1f}])"
        )
    # NOTE: the per-doc control-relative match is a DIAGNOSTIC in Rev 2.1 — it excludes
    # nothing and gates nothing. It voided rows that pole coverage proved measurable (the
    # CDC doc sits at ratio 0.690 with 2 of 2 class-(a) rows fully covered), so row-level
    # validity is measured directly instead of inferred from a document-level average.
    if pole_scoreable_rows is not None and pole_scoreable_rows < min_pole_scoreable:
        failures.append(
            f"only {pole_scoreable_rows} of {n_rows} class-(a) rows are pole-scoreable "
            f"(min {min_pole_scoreable}): the graft cannot see both poles, so a clearance "
            "there would mean nothing"
        )
    return {
        "verdict": "FAIL" if failures else "PASS",
        "failures": failures,
        "rule_basis": G0_RULE_BASIS,
        "per_doc_match": dict(per_doc_match),
        "per_doc_control": dict(per_doc_control or {}),
        "per_doc_ratio": dict(per_doc_ratio or {}),
        "control_ratio_min": control_ratio_min,
        "control_degenerate_below": control_degenerate_below,
        "doc_tiers": dict(doc_tiers),
        "excluded_docs": excluded,
        "control_degenerate_docs": sorted(degenerate_docs),
        "voided_g1_rows": [dict(r) for r in voided_rows],
        "unknown_doc_rows": [dict(r) for r in unknown_doc_rows],
        "v1_hard_counts": list(v1_hard_counts),
        "n_rows": n_rows,
        "band": [lo, hi],
        "reproduction_repeats_in_band": in_band,
        "reproduction_repeats_needed": need,
        "surviving_ab_docs_diagnostic": surviving_ab_docs,
        "min_surviving_docs_retired": min_surviving_docs,
        "docs_below_control_ratio": sorted(docs_below_control_ratio),
        "per_doc_match_is_diagnostic": True,
        "pole_scoreable_rows": pole_scoreable_rows,
        "min_pole_scoreable": min_pole_scoreable,
        "on_failure": (
            "INSTRUMENT_INVALID — the measurement design goes back to the owner as a "
            "re-plan; the prompt is NOT scored and no G1..G5 number about it is reportable"
        ),
    }


def is_e1_covid_row(row: Mapping) -> bool:
    """Evidence-§E1 COVID row (governing age heading absent from every pole chunk)."""
    for field_name in ("row_id", "tension_id", "id"):
        value = str(row.get(field_name) or "")
        if value and any(value.startswith(pre) for pre in E1_COVID_ROW_PREFIXES):
            return True
    return False


def gate_g1(
    *,
    cleared_rows: int,
    n_rows_effective: int,
    v1_cleared_rows: int,
    arm_counts: Sequence[float],
    v1_counts: Sequence[float],
    n_rows_voided: int = 0,
    e1_flagged_rows: Sequence[Mapping] = (),
    carrier_docs_voided: Sequence[str] = (),
    go_band: float = G1_GO_BAND,
    conditional_band: float = G1_CONDITIONAL_BAND,
) -> dict:
    """G1 defect clearance (primary), **Rev-2 banded**.

    Bands on the EFFECTIVE row count (29 − voided): **GO >= 62 %**, **CONDITIONAL 41–61 %**
    (owner decides on the per-family clearance table — an RU-LNG-complete clearance alone may
    justify ship), **NO-GO < 41 %**. Rev 1's binary >= 70 % demanded 87.5 % of the 24-row
    reachable ceiling and would have attributed GDN majority-vote noise to the prompt.

    Two caps, both stated in the scorecard:

    (i) any FAMILY-CARRIER Tier-A doc voided by a G0 exclusion caps the gate at CONDITIONAL
        regardless of the fraction — a GO measured without the 16-row LNG carrier would wear
        a label its data cannot support;
    (ii) the 4 evidence-§E1 COVID rows count toward the GO numerator ONLY when an audit
        attests derivability; otherwise they are reported ``cleared-flagged-pending-audit``,
        excluded from the GO fraction and shown in the CONDITIONAL context.

    The E4 attribution rule (cross-arm separation > within-arm spread) is a third cap — see
    module deviation 6.
    """
    flagged = [dict(r) for r in e1_flagged_rows]
    go_numerator = cleared_rows - len(flagged)
    go_fraction = (go_numerator / n_rows_effective) if n_rows_effective else 0.0
    inclusive_fraction = (cleared_rows / n_rows_effective) if n_rows_effective else 0.0
    v1_clearance = (v1_cleared_rows / n_rows_effective) if n_rows_effective else 0.0
    within = _mean([_mean_pairwise_abs(list(v1_counts)), _mean_pairwise_abs(list(arm_counts))])
    cross = _mean_cross_abs(list(v1_counts), list(arm_counts))
    e4_pass = cross > within

    if go_fraction >= go_band:
        band = "GO"
    elif inclusive_fraction >= conditional_band:
        band = "CONDITIONAL_OWNER_DECISION"
    else:
        band = "NO-GO"

    caps: list[str] = []
    if carrier_docs_voided:
        caps.append(
            "family-carrier Tier-A doc(s) voided by G0 exclusion "
            f"({', '.join(sorted(carrier_docs_voided))}) — capped at CONDITIONAL: a GO "
            "measured without a family carrier would wear a label its data cannot support"
        )
    if not e4_pass:
        caps.append(
            f"E4 attribution not established (cross-arm separation {cross:.3f} <= within-arm "
            f"spread {within:.3f}) — capped at CONDITIONAL, the arms are not distinguishable"
        )
    verdict = band
    if caps and band == "GO":
        verdict = "CONDITIONAL_OWNER_DECISION"
    return {
        "verdict": verdict,
        "band_before_caps": band,
        "caps_applied": caps,
        "failures": [f"clearance band {band}"] if band == "NO-GO" else [],
        "cleared_rows": cleared_rows,
        "n_rows_effective": n_rows_effective,
        "n_rows_voided": n_rows_voided,
        "go_numerator": go_numerator,
        "go_fraction": go_fraction,
        "inclusive_fraction": inclusive_fraction,
        "clearance": go_fraction,
        "e1_flagged_rows": flagged,
        "e1_flag_label": "cleared-flagged-pending-audit",
        "carrier_docs_voided": sorted(carrier_docs_voided),
        "v1_cleared_rows": v1_cleared_rows,
        "v1_clearance": v1_clearance,
        "prompt_attributable": go_fraction - v1_clearance,
        "arm_counts": list(arm_counts),
        "v1_counts": list(v1_counts),
        "arm_count_poisson_upper": poisson_upper_95(int(round(_mean(list(arm_counts))))),
        "within_arm_spread": within,
        "cross_arm_separation": cross,
        "e4_pass": e4_pass,
        "bands": {"go": go_band, "conditional": conditional_band},
        "per_family_table_required": verdict in ("GO", "CONDITIONAL_OWNER_DECISION"),
    }


_G2_METRICS = ("mixed_rate", "keyset_disagreement_rate")


def _g2_metric(name: str, v1_values: Sequence[float], arm_values: Sequence[float]) -> dict:
    v1 = [float(x) for x in v1_values]
    arm = [float(x) for x in arm_values]
    v1_mean, arm_mean = _mean(v1), _mean(arm)
    worst = max(arm) if arm else 0.0
    within = _mean([_mean_pairwise_abs(v1), _mean_pairwise_abs(arm)])
    cross = _mean_cross_abs(v1, arm)
    measurable = v1_mean > 0.0
    reduction = ((v1_mean - arm_mean) / v1_mean) if measurable else None
    worst_reduction = ((v1_mean - worst) / v1_mean) if measurable else None
    e4_pass = cross > within
    if not measurable:
        verdict = "NOT-MEASURABLE"
    elif reduction >= G2_REQUIRED_REDUCTION and e4_pass:
        verdict = "PASS"
    else:
        verdict = "FAIL"
    return {
        "metric": name,
        "v1_values": v1,
        "arm_values": arm,
        "v1_mean": v1_mean,
        "arm_mean": arm_mean,
        "reduction": reduction,
        "required_reduction": G2_REQUIRED_REDUCTION,
        "worst_replicate": worst,
        "worst_replicate_reduction": worst_reduction,
        "halving_target": v1_mean / 2.0,
        "within_arm_spread": within,
        "cross_arm_separation": cross,
        "e4_pass": e4_pass,
        "measurable": measurable,
        "verdict": verdict,
    }


def gate_g2(
    *,
    v1_tier_a: Mapping[str, Sequence[float]],
    arm_tier_a: Mapping[str, Sequence[float]],
    v1_tier_b: Mapping[str, Sequence[float]] | None = None,
    arm_tier_b: Mapping[str, Sequence[float]] | None = None,
) -> dict:
    """G2 scope discipline — **co-primary in Rev 2**, the only corpus-scale quality measure.

    BOTH Tier-A metrics must be reduced by **>= 1/3 on the MEAN across replicates** (the
    effect-size floor) AND satisfy the E4 separation rule (cross-arm separation > within-arm
    spread — the existence proof). The worst replicate is reported alongside; **halving is
    the reported TARGET, not the gate** (n=3 honesty). Tier B is reported, never gated.

    A metric whose v1 basis is 0 is NOT-MEASURABLE — reported, excluded from gating; if both
    are unmeasurable the gate reports NOT-MEASURABLE and "G2 improves" cannot be claimed.
    """
    detail = {m: _g2_metric(m, v1_tier_a.get(m, []), arm_tier_a.get(m, [])) for m in _G2_METRICS}
    failures = [
        (
            f"Tier-A {m}: mean {d['arm_mean']:.4f} vs v1 {d['v1_mean']:.4f} "
            f"(reduction {d['reduction']:.3f} < {G2_REQUIRED_REDUCTION:.3f})"
            if d["reduction"] is not None and d["reduction"] < G2_REQUIRED_REDUCTION
            else f"Tier-A {m}: E4 separation {d['cross_arm_separation']:.4f} <= within-arm "
            f"spread {d['within_arm_spread']:.4f}"
        )
        for m, d in detail.items()
        if d["verdict"] == "FAIL"
    ]
    gated = [d for d in detail.values() if d["measurable"]]
    if not gated:
        verdict = "NOT-MEASURABLE"
    elif failures:
        verdict = "FAIL"
    else:
        verdict = "PASS"
    return {
        "verdict": verdict,
        "failures": failures,
        "rule": (
            "Rev 2: BOTH metrics reduced >= 1/3 on the mean across replicates AND cross-arm "
            "separation > within-arm spread; halving is the reported target, not the gate"
        ),
        "tier_a": detail,
        "tier_b": {
            "gated": False,
            "metrics": {
                m: _g2_metric(m, (v1_tier_b or {}).get(m, []), (arm_tier_b or {}).get(m, []))
                for m in _G2_METRICS
            },
        },
    }


def gate_g3(audit: Mapping | None) -> dict:
    """G3 no-invention: a human/advisory audit of 40 stratified emitted scopes
    (>= 38/40 derivable; any RU-LNG country or COVID age-band invention = automatic FAIL).
    The scorer cannot perform it — it reports PENDING until an audit JSON is supplied."""
    if not audit:
        return {
            "verdict": "PENDING",
            "failures": [],
            "note": "no --g3-audit supplied; orchestrator + Fable audit of 40 stratified scopes",
        }
    audited = int(audit.get("audited", 0))
    derivable = int(audit.get("derivable", 0))
    protected = list(audit.get("protected_family_invention", []) or [])
    failures = []
    if audited and derivable / audited < 38 / 40:
        failures.append(f"{derivable}/{audited} derivable, below 38/40")
    if protected:
        failures.append(f"automatic FAIL: invented values in protected families {protected}")
    return {
        "verdict": "FAIL" if failures else "PASS",
        "failures": failures,
        "audited": audited,
        "derivable": derivable,
        "protected_family_invention": protected,
    }


_FLOOR_TESTS: tuple[tuple[str, Callable[[float], bool]], ...] = (
    ("json_validity", lambda x: x >= FLOOR_JSON_VALIDITY_MIN),
    ("citation_fail_rate", lambda x: x <= FLOOR_CITATION_FAIL_MAX),
)


def gate_g4(
    series: Mapping[str, Mapping[str, Mapping[str, Sequence[float]]]],
    per_doc_floors: Mapping[str, Mapping[str, Mapping[str, float]]],
    gold: Mapping[str, Mapping[str, float]] | None,
    *,
    gated_tiers: Sequence[str] = GATED_TIERS,
    per_family_cfr: Mapping[str, Mapping[str, float]] | None = None,
) -> dict:
    """G4 regression, PER TIER. Tier B is computed and reported but never gated and never
    pooled. The deployed absolute floors (jv >= 0.98, CFR <= 0.18 per doc) are PRIMARY and
    apply to EVERY doc regardless of tier — they are the deployed ``gate_c`` thresholds, and
    a doc that crosses one under the arm but not under v1 fails the gate.

    A doc with no v1 value for a floor metric is **not evaluable**: reported, never silently
    treated as "v1 was equally bad" (which would turn a real crossing into a pass).

    ``per_family_cfr`` is a Rev-2 REPORT addition (never gating): grounding per class-(a)
    family, so the shakedown watch item (rfc768 n=1, CFR 0 → 0.14 on a
    ``table-region not-located``) is adjudicated by family and not buried in a tier mean.
    """
    tiers: dict[str, dict] = {}
    failures = []
    improvements = []
    for tier, metrics in series.items():
        gated = tier in gated_tiers
        rows = {}
        for metric, arms in metrics.items():
            res = compare_metric(metric, arms.get("v1", []), arms.get("arm", []))
            rows[metric] = res
            if not gated:
                continue
            band = f"max(2·SD {2 * res['sd_v1']:.4f}, ε {res['epsilon']:.4f})"
            if res["verdict"] == "FAIL":
                failures.append(f"Tier-{tier} {metric}: Δ{res['delta']:+.4f} exceeds {band}")
            elif res["verdict"] == "IMPROVED":
                # OI-206 defect 2: an out-of-band delta in the metric's improvement
                # direction stays VISIBLE with its delta — it is simply not a failure.
                improvements.append(
                    f"Tier-{tier} {metric}: Δ{res['delta']:+.4f} beyond {band} in the "
                    f"improvement direction ({res['polarity']})"
                )
        tiers[tier] = {"gated": gated, "metrics": rows}

    crossings: list[dict] = []
    not_evaluable: list[dict] = []
    for doc, arms in (per_doc_floors or {}).items():
        v1 = arms.get("v1", {}) or {}
        arm = arms.get("arm", {}) or {}
        for name, ok in _FLOOR_TESTS:
            if name not in arm:
                continue
            arm_ok = ok(float(arm[name]))
            if v1.get(name) is None:
                not_evaluable.append(
                    {
                        "doc_id": doc,
                        "metric": name,
                        "arm": arm[name],
                        "arm_ok": arm_ok,
                        "reason": "no v1 value for this doc/metric",
                    }
                )
                continue
            if not arm_ok and ok(float(v1[name])):
                crossings.append({"doc_id": doc, "metric": name, "v1": v1[name], "arm": arm[name]})
    if crossings:
        failures.append(
            "deployed floor crossed under the arm but not under v1: "
            + ", ".join(f"{c['doc_id']}/{c['metric']}" for c in crossings)
        )

    gold_detail = None
    if gold:
        gold_detail = {}
        for m in ("recall", "precision"):
            v1v = _as_float(gold.get("v1", {}).get(m))
            armv = _as_float(gold.get("arm", {}).get(m))
            d = armv - v1v
            ok_gold = abs(d) <= GOLD_BAND
            gold_detail[m] = {
                "v1": v1v,
                "arm": armv,
                "delta": d,
                "band": GOLD_BAND,
                "verdict": "PASS" if ok_gold else "FAIL",
            }
            if not ok_gold:
                failures.append(f"GOST gold {m} Δ{d:+.3f} outside ±{GOLD_BAND}")
    return {
        "verdict": "FAIL" if failures else "PASS",
        "failures": failures,
        "improvements": improvements,
        "metric_polarity": dict(METRIC_POLARITY),
        "tiers": tiers,
        "floor_crossings": crossings,
        "floor_not_evaluable": not_evaluable,
        "per_family_cfr": {k: dict(v) for k, v in (per_family_cfr or {}).items()},
        "floors": {
            "json_validity_min": FLOOR_JSON_VALIDITY_MIN,
            "citation_fail_max": FLOOR_CITATION_FAIL_MAX,
        },
        "gold": gold_detail,
    }


def gate_g5(
    v1_burden: Mapping[str, float],
    arm_burden: Mapping[str, float],
    unhidden: int = 0,
    vocab_compliance: float | None = None,
    *,
    pooled_docs: Sequence[str] = (),
) -> dict:
    """G5 total artifact burden (hard + scope_mismatch + requirement_gap).

    * total: ``arm_total − unhidden <= poisson_upper_95(v1_total)`` (module deviation 1);
    * key-driven (``incomparable``) scope_mismatch: ``<= v1 + max(2, 0.2 × v1)``;
    * vocabulary compliance >= 90 % is the LEADING INDICATOR, reported not gated.
    """
    v1_total = int(v1_burden.get("total", 0))
    arm_total = int(arm_burden.get("total", 0))
    adjusted = arm_total - int(unhidden)
    total_thr = poisson_upper_95(v1_total)
    v1_key = int(v1_burden.get("key_driven", 0))
    arm_key = int(arm_burden.get("key_driven", 0))
    key_thr = v1_key + max(2.0, 0.2 * v1_key)
    failures = []
    if adjusted > total_thr:
        failures.append(
            f"total artifact burden {adjusted} (arm {arm_total} − {unhidden} unhidden) exceeds "
            f"the 95% Poisson upper bound on the v1 count {v1_total} ({total_thr:.2f})"
        )
    if arm_key > key_thr:
        failures.append(
            f"key-driven scope_mismatch {arm_key} exceeds v1 {v1_key} + max(2, 0.2×v1) "
            f"= {key_thr:.2f}"
        )
    return {
        "verdict": "FAIL" if failures else "PASS",
        "failures": failures,
        "v1_burden": dict(v1_burden),
        "arm_burden": dict(arm_burden),
        "unhidden": int(unhidden),
        "unhidden_note": UNHIDING_NOTE,
        "arm_total_adjusted": adjusted,
        "total_threshold": total_thr,
        "total_threshold_basis": "poisson_upper_95(v1_total)",
        "key_driven_threshold": key_thr,
        "pooled_docs": list(pooled_docs),
        "vocabulary_compliance": {
            "rate": vocab_compliance,
            "target": 0.90,
            "gating": False,
            "verdict": (
                "n/a"
                if vocab_compliance is None
                else ("PASS" if vocab_compliance >= 0.90 else "BELOW-TARGET")
            ),
        },
        "g5_threshold_interpretation": (
            "plan text reads 'v1 total + upper bound of the 95% Poisson interval'; "
            "implemented as the upper bound itself (= v1 total + its Poisson margin), "
            "since the additive reading (~2× v1) would make the gate vacuous"
        ),
    }


# --------------------------------------------------------------------------------------
# scoring pipeline
# --------------------------------------------------------------------------------------
def _class_a_rows(cf_baseline: Mapping, baseline_claims: Mapping | None = None) -> list[dict]:
    """The class-(a) denominator, read from what ``tension_counterfactual``'s CLI actually
    writes.

    The real ``cf-baseline.json`` has NO ``class_a_rows`` key: the rows live in
    ``lifetime_hard_audit`` as entries flagged ``class_a_scope_omission`` (set from
    ``CLASS_A_TENSION_PREFIXES``), carrying ``tension_id`` and ``pole_claims: [a, b]``.
    ``doc_id`` and a family label are derived from the baseline claim rows the poles point
    at. The pre-integration reader looked only for ``class_a_rows`` and returned ``[]``,
    which made the G0 band, the G1 denominator and the per-family table silently vacuous —
    the scorer "ran" and measured nothing.

    An empty result is a HARD ERROR (the C1 principle): a denominator we cannot read must
    never score as "nothing cleared".
    """
    rows = cf_baseline.get("class_a_rows") or cf_baseline.get("class_a") or []
    if rows:
        out = []
        for i, r in enumerate(rows):
            row = dict(r)
            row.setdefault("row_id", row.get("tension_id") or f"row-{i + 1}")
            out.append(row)
        return out

    audit = cf_baseline.get("lifetime_hard_audit") or []
    by_claim: dict[str, Mapping] = {}
    for claims in (baseline_claims or {}).values():
        for c in claims:
            by_claim[str(c.get("claim_id"))] = c
    out = []
    for r in audit:
        if not r.get("class_a_scope_omission"):
            continue
        poles = list(r.get("pole_claims") or [])
        if len(poles) != 2:
            continue
        a, b = str(poles[0]), str(poles[1])
        pole = by_claim.get(a) or by_claim.get(b) or {}
        out.append(
            {
                "row_id": str(r.get("tension_id") or f"{a[:8]}:{b[:8]}"),
                "tension_id": r.get("tension_id"),
                "claim_a_id": a,
                "claim_b_id": b,
                "doc_id": pole.get("doc_id"),
                "family": pole.get("_family") or pole.get("doc_id") or "unknown",
                "verdict": r.get("verdict"),
                "predicted_ttype": r.get("predicted_ttype"),
            }
        )
    if not out:
        raise ValueError(
            "no class-(a) rows found in the cf-baseline: expected either a 'class_a_rows' "
            "list or 'lifetime_hard_audit' entries flagged 'class_a_scope_omission' "
            f"(top-level keys present: {sorted(cf_baseline)}). Refusing to score a vacuous "
            "denominator — every G1 row would silently count as cleared."
        )
    return out


def tiers_from_abset(raw: Mapping) -> dict[str, str]:
    """``{doc_id: tier}`` from the abset export's ``documents`` rows (they carry ``tier``)."""
    out = {}
    for d in (raw or {}).get("documents") or []:
        if isinstance(d, Mapping) and d.get("doc_id") and d.get("tier"):
            out[str(d["doc_id"])] = str(d["tier"])
    return out


def document_labels(raw: Mapping) -> dict[str, str]:
    """``{doc_id: filename}`` from the abset export — the per-family table's row labels."""
    return {
        str(d["doc_id"]): str(d.get("filename") or d["doc_id"])
        for d in (raw or {}).get("documents") or []
        if isinstance(d, Mapping) and d.get("doc_id")
    }


def arm_key_set(arm: Sequence[Mapping]) -> set:
    """Every ``match_keys`` variant the arm claims present — the graft's matching index."""
    return {k for c in arm for k in match_keys(dict(c))}


def claim_matched(claim: Mapping, arm_keys: set) -> bool:
    """Did this ONE baseline claim find >= 1 matched arm claim? (the pole-coverage rule)."""
    return any(k in arm_keys for k in match_keys(dict(claim)))


def claim_match_rate(baseline: Sequence[Mapping], arm: Sequence[Mapping]) -> float:
    """Token-key-only match rate — kept for reference/diagnostics, NOT the G0 primitive."""
    if not baseline:
        return 0.0
    keys = arm_key_set(arm)
    return sum(1 for c in baseline if claim_matched(c, keys)) / len(baseline)


def claims_by_chunk(arm: Sequence[Mapping]) -> dict:
    out: dict = defaultdict(list)
    for c in arm:
        out[c.get("chunk_id")].append(c)
    return out


def span_value_matched(claim: Mapping, by_chunk: Mapping) -> bool:
    """Same chunk AND (range-Jaccard >= 0.5 OR span containment) AND equal ``value_raw``
    (casefolded) AND same polarity.

    ⚠ ``value_norm`` is deliberately NOT used. Measured 2026-07-29 over the real campaign:
    it is NULL on **28,644 of 40,826** baseline claims, and canonical-JSON equality treats
    ``null == null`` — so a value_norm rule silently degenerates into span+polarity for 70%
    of claims while being pass-UNSTABLE exactly where it is populated (**0 of 38** class-(a)
    quantity poles have a null value_norm, and their value_norm jitters run to run). Under
    value_norm the pole coverage measured 9/29; under ``value_raw`` — the pass-stable field
    ``recompute_value`` exists for — it measures 28/29, and all 109 prior misses were
    value_norm jitter with ZERO extraction misses (no missing chunk, span or polarity).
    """
    for c in by_chunk.get(claim.get("chunk_id")) or ():
        if c.get("polarity") != claim.get("polarity"):
            continue
        if (c.get("value_raw") or "").casefold() != (claim.get("value_raw") or "").casefold():
            continue
        a = (int(claim.get("char_start") or 0), int(claim.get("char_end") or 0))
        b = (int(c.get("char_start") or 0), int(c.get("char_end") or 0))
        if _range_jaccard(a, b) >= SPAN_JACCARD_MIN:
            return True
        if (a[0] >= b[0] and a[1] <= b[1]) or (b[0] >= a[0] and b[1] <= a[1]):
            return True
    return False


def hybrid_matched(claim: Mapping, arm_keys: set, by_chunk: Mapping) -> bool:
    """The G0 match primitive: token key OR span+value_raw+polarity (see
    :data:`MATCH_PRIMITIVE_BASIS`). Used for pole coverage and for the per-doc graft/control
    pair ONLY — the graft's own scope-substitution matcher is unchanged."""
    return claim_matched(claim, arm_keys) or span_value_matched(claim, by_chunk)


def hybrid_match_rate(baseline: Sequence[Mapping], arm: Sequence[Mapping]) -> float:
    if not baseline:
        return 0.0
    keys = arm_key_set(arm)
    by_chunk = claims_by_chunk(arm)
    return sum(1 for c in baseline if hybrid_matched(c, keys, by_chunk)) / len(baseline)


def _normalise_baseline_claims(raw: Any) -> dict[str, list[dict]]:
    """Accept ``{doc_id: [claims]}``, ``{"claims": [...]}`` (abset export) or a bare list."""
    if isinstance(raw, Mapping):
        if "claims" in raw and isinstance(raw["claims"], list):
            raw = raw["claims"]
        else:
            return {str(k): [dict(c) for c in v] for k, v in raw.items()}
    by_doc: dict[str, list[dict]] = defaultdict(list)
    for c in raw:
        by_doc[str(c.get("doc_id"))].append(dict(c))
    return dict(by_doc)


def score(
    runs: Sequence[Run],
    cf_baseline: Mapping,
    baseline_claims: Mapping[str, Sequence[Mapping]],
    *,
    tiers: Mapping[str, str],
    arm: str = "v1-scope",
    baseline_arm: str = "v1",
    config: Mapping | None = None,
    g3_audit: Mapping | None = None,
    gold_metrics: Mapping | None = None,
    counterfactual: Any | None = None,
    min_surviving_docs: int = G0_MIN_SURVIVING_DOCS,
    min_pole_scoreable: int = G0_MIN_POLE_SCOREABLE,
    span_jaccard_min: float | None = None,
    e1_audit_pass: bool = False,
    e1_audit: Mapping | None = None,
    doc_labels: Mapping[str, str] | None = None,
) -> dict:
    """Run the full §Gates set (Rev 2) and return the scorecard dict.

    With no runs for the treatment arm the scorer enters **G0-checkpoint mode**: G0 and the
    within-v1 noise floor are scored for real and G1–G5 are reported ``NOT-SCORED``. Forcing
    a card by pointing ``--arm`` at the baseline instead fabricates a zero cross-arm
    separation that reads as a verdict on the prompt.
    """
    tc = counterfactual or _TC_MODULE or _load_tc()
    cfg = dict(config if config is not None else cf_baseline.get("config", {}) or {})
    baseline_claims = {k: [dict(c) for c in v] for k, v in baseline_claims.items()}
    rows = _class_a_rows(cf_baseline, baseline_claims)
    labels = dict(doc_labels or {})
    for r in rows:
        if r.get("doc_id") in labels:
            r["family"] = labels[r["doc_id"]]

    if not tiers:
        raise ValueError(
            "no tiers supplied: pass --tiers <json {doc_id: 'A'|'B'|'C'}>, or an abset whose "
            "'documents' rows carry 'tier'. Without it ZERO docs are scored and every gate "
            "reads empty — exactly the silent failure this check exists to prevent."
        )

    v1_runs = [r for r in runs if r.arm == baseline_arm]
    arm_runs = [r for r in runs if r.arm == arm]
    g0_checkpoint = not arm_runs
    warnings: list[str] = []
    if g0_checkpoint:
        warnings.append(
            f"G0-CHECKPOINT MODE: no runs for the treatment arm {arm!r} — G0 and the "
            "within-v1 noise floor are scored; G1-G5 are NOT-SCORED"
        )
    for label, rs in ((baseline_arm, v1_runs), (arm, arm_runs)):
        if not rs and not g0_checkpoint:
            raise ValueError(f"no runs found for arm {label!r} — nothing to score")
        if not rs:
            continue
        if len(rs) != EXPECTED_REPLICATES:
            warnings.append(
                f"arm {label!r} has {len(rs)} replicate(s), not {EXPECTED_REPLICATES} "
                f"(instr. §5.3): the within-arm SD / noise floor is under-determined"
            )

    docs = sorted(d for d in tiers if d in baseline_claims)
    docset = set(docs)
    run_docs = {d for r in runs for d in r.docs if d}
    reconciliation = {
        "scored_docs": docs,
        "in_tiers_missing_baseline_claims": sorted(set(tiers) - set(baseline_claims)),
        "in_baseline_missing_tier": sorted(set(baseline_claims) - set(tiers)),
        "in_runs_not_scored": sorted(run_docs - docset),
        "expected_but_absent_from_runs": sorted(docset - run_docs),
        "missing_docs_by_run": {
            f"{r.arm}/{r.run_tag}": sorted(docset - r.docs) for r in runs if docset - r.docs
        },
    }
    for k in (
        "in_tiers_missing_baseline_claims",
        "in_runs_not_scored",
        "expected_but_absent_from_runs",
    ):
        if reconciliation[k]:
            warnings.append(f"doc-set reconciliation — {k}: {reconciliation[k]}")
    if reconciliation["missing_docs_by_run"]:
        warnings.append(f"docs absent from a replicate: {reconciliation['missing_docs_by_run']}")

    # C1: a class-(a) row pointing at a doc we cannot score can never mint, so it must never
    # be counted as "cleared" for either arm.
    unknown_rows = [r for r in rows if r.get("doc_id") not in docset]
    known_rows = [r for r in rows if r.get("doc_id") in docset]

    # --- graft + counterfactual per (run, doc) ---------------------------------------
    grafted: dict[tuple, dict[str, dict[str, dict]]] = {}
    reports: dict[tuple, dict[str, dict]] = {}
    pair_states: dict[tuple, dict[str, dict]] = {}
    arm_keys: dict[tuple, dict[str, set]] = {}
    arm_chunks_idx: dict[tuple, dict[str, dict]] = {}
    for run in list(v1_runs) + list(arm_runs):
        grafted[run.key], reports[run.key], pair_states[run.key] = {}, {}, {}
        arm_keys[run.key] = {}
        arm_chunks_idx[run.key] = {}
        for doc in docs:
            base = baseline_claims.get(doc, [])
            gclaims, report = graft(
                base,
                run.claims_by_doc.get(doc, []),
                tc=tc,
                span_jaccard_min=span_jaccard_min,
            )
            by_id = {str(c.get("claim_id")): c for c in gclaims}
            grafted[run.key][doc] = by_id
            reports[run.key][doc] = report
            arm_claims = run.claims_by_doc.get(doc, [])
            arm_keys[run.key][doc] = arm_key_set(arm_claims)
            arm_chunks_idx[run.key][doc] = claims_by_chunk(arm_claims)
            pair_states[run.key][doc] = _pair_states(predict(gclaims, cfg, tc=tc), by_id)

    # --- G0: per-doc match rate + exclusions ------------------------------------------
    per_doc_match: dict[str, float] = {}
    per_doc_match_full_doc: dict[str, float] = {}
    per_doc_reports: dict[str, list[dict]] = {}
    per_doc_control: dict[str, float] = {}
    per_doc_coverage: dict[str, dict] = {}
    for doc in docs:
        rs = [reports[run.key][doc] for run in v1_runs]
        per_doc_reports[doc] = rs
        per_doc_match_full_doc[doc] = _mean([r["match_rate"] for r in rs])
        # A Tier-B doc is driven with `--only-chunks` pole±2, so the WHOLE document's
        # baseline claims are the wrong denominator: rfc8446 read 0.007 that way — a
        # structural G0 exclusion with nothing to say about the arm. Score the match rate
        # over the baseline claims in the chunks the arm actually processed.
        base = baseline_claims.get(doc, [])
        scoped_rates, cover = [], []
        for run in v1_runs:
            arm_chunks = run.chunks_by_doc.get(doc) or set()
            in_scope = [c for c in base if c.get("chunk_id") in arm_chunks]
            cover.append(len(in_scope))
            scoped_rates.append(hybrid_match_rate(in_scope, run.claims_by_doc.get(doc, [])))
        per_doc_match[doc] = _mean(scoped_rates)
        per_doc_coverage[doc] = {
            "baseline_claims": len(base),
            "baseline_claims_in_arm_chunks": _mean(cover),
        }
        # v1-replicate control: the ceiling the baseline->arm match can reach on a
        # non-batch-invariant model. At/near it, the D9 threshold is what is out of range.
        control_pairs = []
        for i, a in enumerate(v1_runs):
            for b in v1_runs[i + 1 :]:
                shared = (a.chunks_by_doc.get(doc) or set()) & (b.chunks_by_doc.get(doc) or set())
                lhs = [c for c in a.claims_by_doc.get(doc, []) if c.get("chunk_id") in shared]
                control_pairs.append(hybrid_match_rate(lhs, b.claims_by_doc.get(doc, [])))
        per_doc_control[doc] = _mean(control_pairs)

    # --- control-relative exclusion (owner re-derivation 2026-07-29) --------------------
    # Rev 2.1 (owner, 2026-07-29): this table is a DIAGNOSTIC. It is computed and reported in
    # full — graft, own v1<->v1 control, ratio against the 0.75 reference line, degenerate
    # list — but it EXCLUDES NOTHING and gates nothing. It voided rows that pole coverage
    # proved measurable (CDC ratio 0.690 with 2 of 2 rows fully covered), so row-level
    # validity is measured directly instead of inferred from a document-level average.
    per_doc_ratio: dict[str, float | None] = {}
    degenerate: set[str] = set()
    below_ratio: set[str] = set()
    for doc in docs:
        ctrl, m = per_doc_control[doc], per_doc_match[doc]
        per_doc_ratio[doc] = (m / ctrl) if ctrl > 0 else None
        if ctrl < G0_CONTROL_DEGENERATE_BELOW:
            degenerate.add(doc)
            continue
        if m < G0_CONTROL_RATIO_MIN * ctrl:
            below_ratio.add(doc)
    excluded: set[str] = set()  # no doc is ever excluded on the match diagnostic
    surviving = list(docs)
    surviving_ab = [d for d in surviving if tiers.get(d) in ("A", "B")]
    below_ratio_ab = [d for d in below_ratio if tiers.get(d) in ("A", "B")]

    # --- pole coverage: can the graft SEE both poles of each class-(a) row? -------------
    pole_coverage: dict[str, dict] = {}
    for row in known_rows:
        doc = row.get("doc_id")
        base_claims = {str(c.get("claim_id")): c for c in baseline_claims.get(doc, [])}
        pids = (str(row["claim_a_id"]), str(row["claim_b_id"]))

        def _cover(runs_, pids=pids, doc=doc, base_claims=base_claims):
            """(hybrid-both, token-both, token->=1) per replicate for one row."""
            hyb, tok_both, tok_any = [], [], []
            for run in runs_:
                keys = arm_keys[run.key].get(doc, set())
                by_chunk = arm_chunks_idx[run.key].get(doc, {})
                h = [
                    (pid in base_claims) and hybrid_matched(base_claims[pid], keys, by_chunk)
                    for pid in pids
                ]
                t = [(pid in base_claims) and claim_matched(base_claims[pid], keys) for pid in pids]
                hyb.append(all(h))
                tok_both.append(all(t))
                tok_any.append(any(t))
            return hyb, tok_both, tok_any

        per_run, tok_both_run, tok_any_run = _cover(v1_runs)
        arm_run = _cover(arm_runs)[0] if arm_runs else []
        pole_coverage[row["row_id"]] = {
            "row_id": row["row_id"],
            "doc_id": doc,
            "family": row.get("family"),
            "replicates_covered": sum(per_run),
            "replicates": len(per_run),
            "scoreable": sum(per_run) >= POLE_COVERAGE_MAJORITY,
            # MAJOR-1: the graft SUBSTITUTES scope only on TOKEN-key matches, so a row whose
            # poles are merely hybrid-matchable is measurable but not graft-actionable.
            "token_both_poles": sum(tok_both_run) >= POLE_COVERAGE_MAJORITY,
            "token_any_pole": sum(tok_any_run) >= POLE_COVERAGE_MAJORITY,
            # MINOR-6: arm-side coverage, diagnostic only — a treatment-arm matching collapse
            # is instrument trouble, never evidence that the prompt is bad.
            "arm_replicates_covered": sum(arm_run),
            "arm_replicates": len(arm_run),
            "arm_scoreable": bool(arm_run) and sum(arm_run) >= POLE_COVERAGE_MAJORITY,
        }
    pole_scoreable = sum(1 for v in pole_coverage.values() if v["scoreable"])

    # Rows are voided ONLY by pole coverage now.
    voided = []
    live_rows = []
    for row in known_rows:
        if pole_coverage[row["row_id"]]["scoreable"]:
            live_rows.append(row)
        else:
            voided.append(dict(row, void_reason="pole-coverage"))

    def _majorities(runs_: Sequence[Run], docs_: Sequence[str]) -> dict:
        acc: dict[tuple, list[dict]] = defaultdict(list)
        for run in runs_:
            for doc in docs_:
                for pk, st in pair_states[run.key][doc].items():
                    acc[pk].append(st)
        return {pk: _majority(sts, len(runs_)) for pk, sts in acc.items()}

    v1_major = _majorities(v1_runs, surviving)
    arm_major = _majorities(arm_runs, surviving)

    def _row_hard(run: Run, row: Mapping) -> bool:
        pk = _pair_key(str(row.get("claim_a_id")), str(row.get("claim_b_id")))
        st = pair_states[run.key].get(row.get("doc_id"), {}).get(pk)
        return bool(st and st.get("mints") and st.get("ttype") == "hard")

    # The reproduction band and the per-doc exclusions are INDEPENDENT G0 sub-checks. Counting
    # the census over ``live_rows`` couples them: a match-rate sweep empties the row set, the
    # count collapses to 0 and the band (sized on the full census) can never be met — the
    # reproduction check then reports a failure it never actually tested. Count over every
    # readable class-(a) row; ``live_rows`` stays G1's effective denominator.
    v1_hard_counts = [sum(1 for r in known_rows if _row_hard(run, r)) for run in v1_runs]
    arm_hard_counts = [sum(1 for r in known_rows if _row_hard(run, r)) for run in arm_runs]

    def _cleared(runs_: Sequence[Run]) -> tuple[int, list[dict]]:
        need = len(runs_) // 2 + 1 if runs_ else 1
        detail, cleared = [], 0
        for row in live_rows:
            hard = sum(1 for run in runs_ if _row_hard(run, row))
            is_cleared = hard < need
            cleared += 1 if is_cleared else 0
            detail.append(
                {
                    "row_id": row.get("row_id"),
                    "doc_id": row.get("doc_id"),
                    "family": row.get("family"),
                    "hard_runs": hard,
                    "runs": len(runs_),
                    "majority_needed": need,
                    "cleared": is_cleared,
                }
            )
        return cleared, detail

    arm_cleared, arm_detail = _cleared(arm_runs)
    v1_cleared, v1_detail = _cleared(v1_runs)
    arm_clear_counts = [sum(1 for r in live_rows if not _row_hard(run, r)) for run in arm_runs]
    v1_clear_counts = [sum(1 for r in live_rows if not _row_hard(run, r)) for run in v1_runs]

    g0 = gate_g0(
        per_doc_match=per_doc_match,
        per_doc_control=per_doc_control,
        per_doc_ratio=per_doc_ratio,
        excluded_docs=excluded,
        degenerate_docs=degenerate,
        docs_below_control_ratio=below_ratio,
        doc_tiers={d: tiers.get(d, "?") for d in docs},
        v1_hard_counts=v1_hard_counts,
        n_rows=len(known_rows),
        voided_rows=voided,
        surviving_ab_docs=len(surviving_ab) - len(below_ratio_ab),
        min_surviving_docs=min_surviving_docs,
        pole_scoreable_rows=pole_scoreable,
        min_pole_scoreable=min_pole_scoreable,
        unknown_doc_rows=unknown_rows,
    )
    tok_both = sum(1 for v in pole_coverage.values() if v["token_both_poles"])
    tok_any = sum(1 for v in pole_coverage.values() if v["token_any_pole"])
    graft_actionable = {
        "hybrid_both_poles": pole_scoreable,
        "token_both_poles": tok_both,
        "token_at_least_one_pole": tok_any,
        "n_rows": len(known_rows),
        "note": (
            "the graft SUBSTITUTES scope only where the TOKEN key matches, so a row that is "
            "pole-covered via span+value_raw is measurable but not necessarily "
            "graft-actionable: a row with neither pole token-matched can change verdict only "
            "through baseline noise, never through the arm's scope"
        ),
    }
    g0["graft_actionable"] = graft_actionable
    if arm_runs:
        g0["arm_pole_coverage_diagnostic"] = {
            "scoreable": sum(1 for v in pole_coverage.values() if v["arm_scoreable"]),
            "n_rows": len(known_rows),
            "note": (
                "treatment-arm pole coverage, DIAGNOSTIC ONLY: a collapse here is instrument "
                "trouble (the arm's claims stopped matching), never evidence about the prompt"
            ),
        }
    g0["pole_coverage"] = pole_coverage
    g0["pole_coverage_by_family"] = {
        fam: {
            "rows": len(rs),
            "scoreable": sum(1 for r in rs if r["scoreable"]),
            "docs": sorted({r["doc_id"] for r in rs if r["doc_id"]}),
        }
        for fam, rs in sorted(
            _group_by(pole_coverage.values(), lambda r: r["family"] or "unknown").items()
        )
    }
    g0["replicate_control_match"] = per_doc_control
    g0["per_doc_match_full_doc"] = per_doc_match_full_doc
    g0["per_doc_coverage"] = per_doc_coverage
    g0["match_primitive"] = MATCH_PRIMITIVE_BASIS
    g0["match_rate_basis"] = (
        "baseline claims restricted to the chunks the arm processed (Tier-B docs are driven "
        "with --only-chunks pole±2); the unscoped full-document rate is reported alongside, "
        "as is the v1-replicate control = the ceiling this substrate allows"
    )
    e1_attested = bool(e1_audit_pass) or bool(
        (e1_audit or {}).get("pass") or (e1_audit or {}).get("derivable")
    )
    cleared_ids = {d["row_id"] for d in arm_detail if d["cleared"]}
    e1_flagged = (
        []
        if e1_attested
        else [r for r in live_rows if r["row_id"] in cleared_ids and is_e1_covid_row(r)]
    )
    # Family-carrier cap (G1 CONDITIONAL protection), Rev 2.1: a carrier is "lost" when ALL
    # of its class-(a) rows are voided by pole coverage — a GO measured without the 16-row
    # LNG carrier would still be wearing a label its data cannot support.
    carrier_docs = {r.get("doc_id") for r in rows if r.get("doc_id")}
    carrier_voided = []
    for d in sorted(carrier_docs):
        if tiers.get(d) != "A":
            continue
        doc_rows = [r for r in known_rows if r.get("doc_id") == d]
        if doc_rows and all(not pole_coverage[r["row_id"]]["scoreable"] for r in doc_rows):
            carrier_voided.append(d)
    g1 = gate_g1(
        cleared_rows=arm_cleared,
        n_rows_effective=len(live_rows),
        v1_cleared_rows=v1_cleared,
        arm_counts=arm_clear_counts,
        v1_counts=v1_clear_counts,
        n_rows_voided=len(voided),
        e1_flagged_rows=e1_flagged,
        carrier_docs_voided=carrier_voided,
    )
    live_ids = {r["row_id"] for r in live_rows}
    ceiling_rows = sum(
        1 for rid, v in pole_coverage.items() if rid in live_ids and v["token_any_pole"]
    )
    g1["graft_actionable"] = dict(
        graft_actionable,
        n_rows_effective=len(live_rows),
        prompt_attributable_ceiling_rows=ceiling_rows,
        prompt_attributable_ceiling=(ceiling_rows / len(live_rows)) if live_rows else 0.0,
        disclosure=(
            f"PROMPT-ATTRIBUTABLE CEILING {ceiling_rows}/{len(live_rows)}: only rows with at "
            "least one TOKEN-matched pole can be re-scoped by the graft. Rows outside this "
            "ceiling can clear only via baseline noise, so a NO-GO or CONDITIONAL verdict "
            "must be read against it — the band is not reachable above the ceiling."
        ),
    )
    g1["e1_audit_attested"] = e1_attested
    g1["family_carrier_docs"] = sorted(d for d in carrier_docs if d)
    g1["per_row"] = arm_detail
    g1["per_row_v1"] = v1_detail
    g1["arm_hard_counts"] = arm_hard_counts
    g1["n_rows_unknown_doc"] = len(unknown_rows)

    # --- per-tier metric series -------------------------------------------------------
    tier_names = sorted({tiers.get(d, "?") for d in surviving})
    tier_docs = {t: [d for d in surviving if tiers.get(d) == t] for t in tier_names}
    stats: dict[tuple, dict[str, dict]] = {
        run.key: {t: _tier_stats(run, tier_docs[t]) for t in tier_names}
        for run in list(v1_runs) + list(arm_runs)
    }
    series = {
        t: {
            m: {
                "v1": [stats[r.key][t][m] for r in v1_runs],
                "arm": [stats[r.key][t][m] for r in arm_runs],
            }
            for m in GUARD_METRICS
        }
        for t in tier_names
    }

    if g0_checkpoint:
        # Only the baseline arm exists: score G0 + the within-v1 noise floor for real and
        # mark every prompt-facing gate NOT-SCORED. (Passing --arm v1 to force a card
        # instead fabricates a zero cross-arm separation that reads as a prompt verdict.)
        # The noise floor is a property of the REPLICATES, not of the graft: compute it over
        # every scored doc, so a G0 exclusion sweep cannot erase the one number the owner
        # needs to re-plan the measurement.
        all_tiers = sorted({tiers.get(d, "?") for d in docs})
        all_tier_docs = {t: [d for d in docs if tiers.get(d) == t] for t in all_tiers}
        all_stats = {
            run.key: {t: _tier_stats(run, all_tier_docs[t]) for t in all_tiers} for run in v1_runs
        }
        noise = {}
        for t in all_tiers:
            noise[t] = {}
            for m in GUARD_METRICS:
                vals = [all_stats[r.key][t][m] for r in v1_runs]
                mean, sd = _mean(vals), _sd(vals)
                eps = epsilon_for(m, mean)
                noise[t][m] = {
                    "v1_values": vals,
                    "mean": mean,
                    "sd": sd,
                    "epsilon": eps,
                    "gate_threshold": max(2.0 * sd, eps),
                    "docs": all_tier_docs[t],
                }
        stub = {
            "verdict": "NOT-SCORED",
            "failures": [],
            "note": f"awaiting the {arm!r} arm; this is a G0 checkpoint",
        }
        return {
            "generated_at": datetime.now(UTC).isoformat(),
            "gates_revision": GATES_REVISION,
            "mode": "G0_CHECKPOINT",
            "ship_rule": "not applicable — the treatment arm has not run",
            "arms": {"baseline": baseline_arm, "treatment": arm},
            "warnings": warnings,
            "matching": {
                "key": "tension_counterfactual.scope_blind_key (expanded by match_keys)",
                "g0_match_primitive": MATCH_PRIMITIVE_BASIS,
                "graft_substitution_matcher": "UNCHANGED (tension_counterfactual.graft_scope)",
                "graft_ambiguity_caveat": GRAFT_AMBIGUITY_CAVEAT,
                "span_jaccard_min": span_jaccard_min,
                "span_rule_applied": span_jaccard_min is not None,
            },
            "doc_set_reconciliation": reconciliation,
            "noise_floor": noise,
            "runs": [
                {
                    "arm": r.arm,
                    "run_tag": r.run_tag,
                    "prompt_sha": sorted(r.prompt_shas),
                    "n_chunk_pass_records": len(r.records),
                    "n_converged_records": len(r.converged),
                    "other_record_types": {k: len(v) for k, v in r.other.items()},
                    "claims_source": r.claims_source,
                    "n_docs": len([d for d in r.docs if d]),
                }
                for r in runs
            ],
            "docs": {
                d: {
                    "tier": tiers.get(d, "?"),
                    "label": labels.get(d, d),
                    "excluded": d in excluded,
                    "match_rate_v1": per_doc_match[d],
                    "match_rate_v1_full_doc": per_doc_match_full_doc[d],
                    "replicate_control": per_doc_control[d],
                    "coverage": per_doc_coverage[d],
                    "graft_reports_v1": per_doc_reports[d],
                    "baseline_claims": len(baseline_claims.get(d, [])),
                }
                for d in docs
            },
            "families": {},
            "gates": {
                "G0": g0,
                "G1": dict(stub),
                "G2": dict(stub),
                "G3": dict(stub),
                "G4": dict(stub),
                "G5": dict(stub),
            },
            "verdict": (
                "INSTRUMENT_INVALID"
                if g0["verdict"] == "FAIL"
                else "G0_CHECKPOINT_PASS (the prompt is not scored — run the treatment arm)"
            ),
        }

    per_doc_floors: dict[str, dict[str, dict[str, float]]] = {}
    for doc in surviving:
        v1s = [_guard_stats(r, [doc]) for r in v1_runs if doc in r.docs]
        arms = [_guard_stats(r, [doc]) for r in arm_runs if doc in r.docs]
        entry: dict[str, dict[str, float]] = {"v1": {}, "arm": {}}
        if v1s:
            entry["v1"] = {
                "json_validity": _mean([s["json_validity"] for s in v1s]),
                "citation_fail_rate": _mean([s["citation_fail_rate"] for s in v1s]),
            }
        if arms:
            entry["arm"] = {
                "json_validity": _mean([s["json_validity"] for s in arms]),
                "citation_fail_rate": _mean([s["citation_fail_rate"] for s in arms]),
            }
        per_doc_floors[doc] = entry

    def _tier_mean(runs_: Sequence[Run], tier: str, metric: str) -> float:
        if tier not in tier_docs:
            return 0.0
        return _mean([stats[r.key][tier][metric] for r in runs_])

    def _tier_series(runs_: Sequence[Run], tier: str, metric: str) -> list[float]:
        if tier not in tier_docs:
            return []
        return [stats[r.key][tier][metric] for r in runs_]

    g2 = gate_g2(
        v1_tier_a={m: _tier_series(v1_runs, "A", m) for m in _G2_METRICS},
        arm_tier_a={m: _tier_series(arm_runs, "A", m) for m in _G2_METRICS},
        v1_tier_b={m: _tier_series(v1_runs, "B", m) for m in _G2_METRICS},
        arm_tier_b={m: _tier_series(arm_runs, "B", m) for m in _G2_METRICS},
    )
    g3 = gate_g3(g3_audit)

    # Rev-2 report addition: grounding per class-(a) family (never gating).
    family_docs: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        if row.get("doc_id") in surviving:
            family_docs[row.get("family") or "unknown"].add(row["doc_id"])
    per_family_cfr = {
        fam: {
            "docs": sorted(fdocs),
            "v1": _mean([_guard_stats(r, sorted(fdocs))["citation_fail_rate"] for r in v1_runs]),
            "arm": _mean([_guard_stats(r, sorted(fdocs))["citation_fail_rate"] for r in arm_runs]),
        }
        for fam, fdocs in sorted(family_docs.items())
    }
    for row in per_family_cfr.values():
        row["delta"] = row["arm"] - row["v1"]
    g4 = gate_g4(series, per_doc_floors, gold_metrics, per_family_cfr=per_family_cfr)

    # --- G5 burden over the pooled (non-Tier-B) surviving docs -------------------------
    pooled = [d for d in surviving if tiers.get(d) != "B"]

    def _pooled_pairs(major: Mapping[tuple, Mapping], runs_: Sequence[Run]) -> dict:
        keep: set = set()
        for run in runs_:
            for doc in pooled:
                keep |= set(pair_states[run.key][doc])
        return {pk: st for pk, st in major.items() if pk in keep}

    v1_pooled = _pooled_pairs(v1_major, v1_runs)
    arm_pooled = _pooled_pairs(arm_major, arm_runs)
    unhidden = unhidden_pairs(v1_pooled, arm_pooled)
    arm_vocab = _mean(
        [
            vocabulary_compliance([c for d in pooled for c in r.claims_by_doc.get(d, ())])["rate"]
            for r in arm_runs
        ]
    )
    g5 = gate_g5(
        burden(v1_pooled),
        burden(arm_pooled),
        unhidden=len(unhidden),
        vocab_compliance=arm_vocab,
        pooled_docs=pooled,
    )
    g5["unhidden_pairs"] = [list(pk) for pk in unhidden]

    gates = {"G0": g0, "G1": g1, "G2": g2, "G3": g3, "G4": g4, "G5": g5}
    # Rev-2 ship rule: SHIP iff G0 holds AND (G1 = GO, or G1 = CONDITIONAL + owner approval
    # on the per-family table) AND G2 improves AND G3, G4, G5 all pass.
    safety_failed = [g for g in ("G3", "G4", "G5") if gates[g]["verdict"] == "FAIL"]
    if g0["verdict"] == "FAIL":
        verdict = "INSTRUMENT_INVALID"
    elif safety_failed:
        verdict = f"NO-GO ({', '.join(safety_failed)} — safety gate)"
    elif g2["verdict"] == "FAIL":
        verdict = "NO-GO (G2 — scope discipline did not improve)"
    elif g1["verdict"] == "NO-GO":
        verdict = "NO-GO (G1 — clearance below the 41% band)"
    elif g2["verdict"] == "NOT-MEASURABLE":
        verdict = "NO-GO (G2 not measurable — the v1 basis is 0, 'G2 improves' is unprovable)"
    elif g1["verdict"] == "CONDITIONAL_OWNER_DECISION":
        suffix = " (G3 audit outstanding)" if g3["verdict"] == "PENDING" else ""
        verdict = "CONDITIONAL_OWNER_DECISION" + suffix
    elif g3["verdict"] == "PENDING":
        verdict = "GO-PENDING-G3 (no-invention audit outstanding)"
    else:
        verdict = "GO"

    families: dict[str, dict] = {}
    for row in rows:
        fam = families.setdefault(
            row.get("family") or "unknown",
            {
                "rows": 0,
                "voided": 0,
                "unknown_doc": 0,
                "cleared_arm": 0,
                "cleared_v1": 0,
                "docs": set(),
            },
        )
        fam["rows"] += 1
        fam["docs"].add(row.get("doc_id"))
        if row.get("doc_id") not in docset:
            fam["unknown_doc"] += 1
        elif not pole_coverage.get(row["row_id"], {}).get("scoreable", True):
            # Rev 2.1: rows are voided by POLE COVERAGE, never by the retired doc-exclusion
            # dict (which is now always empty — this counter silently read 0 for every family).
            fam["voided"] += 1
    by_arm = {d["row_id"]: d for d in arm_detail}
    by_v1 = {d["row_id"]: d for d in v1_detail}
    for row in live_rows:
        fam = families[row.get("family") or "unknown"]
        fam["cleared_arm"] += 1 if by_arm.get(row["row_id"], {}).get("cleared") else 0
        fam["cleared_v1"] += 1 if by_v1.get(row["row_id"], {}).get("cleared") else 0
    for fam in families.values():
        fam["docs"] = sorted(x for x in fam["docs"] if x)

    def _wall_clock(run: Run) -> dict:
        starts = [
            _as_float(r["timing"]["started_at"])
            for r in run.records
            if isinstance(r.get("timing"), Mapping) and r["timing"].get("started_at") is not None
        ]
        ends = [
            _as_float(r["timing"]["finished_at"])
            for r in run.records
            if isinstance(r.get("timing"), Mapping) and r["timing"].get("finished_at") is not None
        ]
        elapsed = sum(
            _as_float(r["timing"].get("elapsed_s", 0))
            for r in run.records
            if isinstance(r.get("timing"), Mapping)
        )
        span = (max(ends) - min(starts)) if starts and ends else None
        return {
            "run": f"{run.arm}/{run.run_tag}",
            "span_s": span,
            "sum_elapsed_s": elapsed,
            "wall_clock_s": span if span is not None else elapsed,
        }

    wc_v1 = [_wall_clock(r) for r in v1_runs]
    wc_arm = [_wall_clock(r) for r in arm_runs]
    v1_wall = _mean([w["wall_clock_s"] for w in wc_v1])
    arm_wall = _mean([w["wall_clock_s"] for w in wc_arm])
    wall_ratio = (arm_wall / v1_wall) if v1_wall else None
    wall_flag = bool(wall_ratio is not None and wall_ratio > WALL_CLOCK_ATTENTION_RATIO)
    if wall_flag:
        warnings.append(
            f"cost attention (REPORT-ONLY, never a gate): {arm} wall-clock is "
            f"{wall_ratio:.2f}× {baseline_arm}, above the {WALL_CLOCK_ATTENTION_RATIO}× "
            "pre-stated threshold — run capacity is T2's question"
        )

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "gates_revision": GATES_REVISION,
        "ship_rule": (
            "SHIP iff G0 holds AND (G1 = GO, or G1 = CONDITIONAL + owner approval on the "
            "per-family table) AND G2 improves AND G3, G4, G5 all pass"
        ),
        "arms": {"baseline": baseline_arm, "treatment": arm},
        "warnings": warnings,
        "wall_clock": {
            "per_run": wc_v1 + wc_arm,
            "baseline_mean_s": v1_wall,
            "treatment_mean_s": arm_wall,
            "ratio": wall_ratio,
            "attention_threshold": WALL_CLOCK_ATTENTION_RATIO,
            "attention_flag": wall_flag,
            "gating": False,
        },
        "matching": {
            "key": "tension_counterfactual.scope_blind_key (expanded by match_keys)",
            "g0_match_primitive": MATCH_PRIMITIVE_BASIS,
            "graft_substitution_matcher": "UNCHANGED (tension_counterfactual.graft_scope)",
            "graft_ambiguity_caveat": GRAFT_AMBIGUITY_CAVEAT,
            "span_jaccard_min": span_jaccard_min,
            "span_rule_applied": span_jaccard_min is not None,
            "note": (
                "the plan's matcher is the scope-blind key; instr. §3.6's "
                "_range_jaccard >= 0.5 gate is opt-in via --span-jaccard-min"
            ),
        },
        "doc_set_reconciliation": reconciliation,
        "runs": [
            {
                "arm": r.arm,
                "run_tag": r.run_tag,
                "prompt_sha": sorted(r.prompt_shas),
                "n_chunk_pass_records": len(r.records),
                "n_converged_records": len(r.converged),
                "other_record_types": {k: len(v) for k, v in r.other.items()},
                "claims_source": r.claims_source,
                "n_docs": len([d for d in r.docs if d]),
            }
            for r in runs
        ],
        "docs": {
            d: {
                "tier": tiers.get(d, "?"),
                "excluded": d in excluded,
                "label": labels.get(d, d),
                "match_rate_v1": per_doc_match[d],
                "match_rate_v1_full_doc": per_doc_match_full_doc[d],
                "replicate_control": per_doc_control[d],
                "coverage": per_doc_coverage[d],
                "graft_reports_v1": per_doc_reports[d],
                "baseline_claims": len(baseline_claims.get(d, [])),
            }
            for d in docs
        },
        "tier_stats": {f"{k[0]}/{k[1]}": v for k, v in stats.items()},
        "families": families,
        "gates": gates,
        "verdict": verdict,
    }


# --------------------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------------------
def _fmt(v: Any) -> str:
    if isinstance(v, float):
        return f"{v:.4f}"
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False, sort_keys=True, default=str)
    if isinstance(v, list | tuple):
        return json.dumps(list(v), ensure_ascii=False, default=str)
    return str(v)


def _kv_table(d: Mapping, keys: Sequence[str]) -> list[str]:
    out = ["| input | value |", "|---|---|"]
    for k in keys:
        if k in d:
            out.append(f"| `{k}` | {_fmt(d[k])} |")
    return out


def _g0_doc_table(card: Mapping, g0: Mapping) -> list[str]:
    """Per-doc control-vs-graft table + the exclusion / degenerate / pole-coverage report."""
    L = [
        "",
        f"*Match primitive:* {g0.get('match_primitive', MATCH_PRIMITIVE_BASIS)}",
        "",
        f"*Graft substitution matcher:* UNCHANGED — {GRAFT_AMBIGUITY_CAVEAT}",
        "",
        f"*Rule basis:* {g0.get('rule_basis', G0_RULE_BASIS)}",
        "",
        "**Per-doc control-relative match — DIAGNOSTIC ONLY: excludes nothing, gates "
        f"nothing.** The {g0.get('control_ratio_min', G0_CONTROL_RATIO_MIN):g} reference "
        "line is marked `<ref` for orientation; a control below "
        f"{g0.get('control_degenerate_below', G0_CONTROL_DEGENERATE_BELOW):g} is marked "
        "`degenerate` (no signal). Rows are voided by POLE COVERAGE alone.",
        "",
        "| doc | tier | graft match | v1↔v1 control | ratio | full-doc | "
        "baseline claims (in-arm-chunks) | diagnostic |",
        "|---|---|---:|---:|---:|---:|---|---|",
    ]
    for d, info in card["docs"].items():
        cov = info.get("coverage", {})
        ratio = (g0.get("per_doc_ratio") or {}).get(d)
        status = (
            "degenerate"
            if d in (g0.get("control_degenerate_docs") or [])
            else ("<ref" if d in (g0.get("docs_below_control_ratio") or []) else "")
        )
        L.append(
            f"| {info.get('label', d)} | {info['tier']} | {info['match_rate_v1']:.3f} | "
            f"{info.get('replicate_control', 0.0):.3f} | "
            f"{'n/a' if ratio is None else format(ratio, '.3f')} | "
            f"{info.get('match_rate_v1_full_doc', 0.0):.3f} | "
            f"{cov.get('baseline_claims')} ({cov.get('baseline_claims_in_arm_chunks')}) | "
            f"{status} |"
        )
    L.append("")
    L.append(
        f"below the {g0.get('control_ratio_min', G0_CONTROL_RATIO_MIN):g} reference "
        f"(NOT excluded): {_fmt(g0.get('docs_below_control_ratio', []))} · "
        f"control-degenerate: {_fmt(g0.get('control_degenerate_docs', []))} · "
        f"Tier-A/B docs at/above the reference (reported, min-surviving-docs RETIRED as a "
        f"gate): {g0.get('surviving_ab_docs_diagnostic')}"
    )
    ga = g0.get("graft_actionable") or {}
    if ga:
        L += [
            "",
            "**Graft-actionable rows** — the graft substitutes scope only on TOKEN-key "
            "matches, so pole coverage (measurability) and graft-actionability differ:",
            "",
            "| basis | rows |",
            "|---|---:|",
            f"| pole-covered (hybrid, both poles) | {ga.get('hybrid_both_poles')}/"
            f"{ga.get('n_rows')} |",
            f"| token-matched, BOTH poles | {ga.get('token_both_poles')}/{ga.get('n_rows')} |",
            f"| token-matched, ≥1 pole | {ga.get('token_at_least_one_pole')}/{ga.get('n_rows')} |",
        ]
        if ga.get("disclosure"):
            L += ["", f"⚠ {ga['disclosure']}"]
    arm_cov = g0.get("arm_pole_coverage_diagnostic")
    if arm_cov:
        L += [
            "",
            f"**Treatment-arm pole coverage (diagnostic)**: {arm_cov['scoreable']}/"
            f"{arm_cov['n_rows']} — {arm_cov['note']}",
        ]
    if g0.get("voided_g1_rows"):
        L += [
            "",
            "**Voided rows** (pole coverage — the graft cannot see both poles):",
            "",
            "| row_id | doc | family | replicates covered | reason |",
            "|---|---|---|---:|---|",
        ]
        cov = g0.get("pole_coverage") or {}
        for r in g0["voided_g1_rows"]:
            c = cov.get(r.get("row_id"), {})
            L.append(
                f"| `{r.get('row_id')}` | {r.get('doc_id')} | {r.get('family')} | "
                f"{c.get('replicates_covered')}/{c.get('replicates')} | "
                f"{r.get('void_reason')} |"
            )
    if g0.get("pole_coverage_by_family"):
        L += [
            "",
            f"**Pole coverage** — {g0.get('pole_scoreable_rows')} of {g0.get('n_rows')} "
            f"class-(a) rows scoreable (min {g0.get('min_pole_scoreable')}); a row is "
            f"scoreable when BOTH poles matched an arm claim in ≥ {POLE_COVERAGE_MAJORITY} "
            "replicates:",
            "",
            "| family | rows | pole-scoreable | docs |",
            "|---|---:|---:|---|",
        ]
        for fam, r in g0["pole_coverage_by_family"].items():
            L.append(f"| {fam} | {r['rows']} | {r['scoreable']} | {', '.join(r['docs'])} |")
    return L


def _render_g0_checkpoint(card: Mapping) -> str:
    """G0-checkpoint scorecard: validity + noise floor only, no prompt verdict."""
    g0 = card["gates"]["G0"]
    L = [
        "# OI-144 scope-key A/B — G0 checkpoint",
        "",
        f"**Governing gate definition: {card.get('gates_revision', GATES_REVISION)}**",
        "",
        f"*generated* `{card['generated_at']}` · baseline arm `{card['arms']['baseline']}` · "
        f"treatment arm `{card['arms']['treatment']}` (NOT RUN)",
        "",
        f"## Verdict: **{card['verdict']}**",
        "",
        "G1–G5 are **NOT-SCORED**: only the baseline arm exists, so nothing here is a "
        "statement about the prompt.",
        "",
    ]
    if card.get("warnings"):
        L.append("> ⚠ **Warnings**")
        L += [f"> - {w}" for w in card["warnings"]]
        L.append("")
    L.append("### G0 — graft-reproduction precondition (D9)")
    L.append("")
    L += _kv_table(
        g0,
        [
            "v1_hard_counts",
            "n_rows",
            "band",
            "reproduction_repeats_in_band",
            "reproduction_repeats_needed",
            "control_ratio_min",
            "control_degenerate_below",
            "surviving_ab_docs_diagnostic",
            "pole_scoreable_rows",
            "min_pole_scoreable",
            "rule_basis",
            "match_primitive",
            "match_rate_basis",
        ],
    )
    L.append("")
    L += _g0_doc_table(card, g0)
    for f in g0["failures"]:
        L.append(f"- ❌ {f}")
    if g0["verdict"] == "FAIL":
        L.append("")
        L.append(f"> ⛔ **{g0['on_failure']}**")
    L.append("")
    L.append("### Within-v1 noise floor (the G4 gate thresholds these replicates imply)")
    L.append("")
    for tier, metrics in (card.get("noise_floor") or {}).items():
        L.append(f"**Tier {tier}**")
        L.append("")
        L.append("| metric | v1 values | mean | SD | ε | gate threshold |")
        L.append("|---|---|---:|---:|---:|---:|")
        for m, r in metrics.items():
            L.append(
                f"| {m} | {_fmt([round(x, 4) for x in r['v1_values']])} | {r['mean']:.4f} | "
                f"{r['sd']:.4f} | {r['epsilon']:.4f} | {r['gate_threshold']:.4f} |"
            )
        L.append("")
    return "\n".join(L)


def render_markdown(card: Mapping) -> str:
    g = card["gates"]
    if card.get("mode") == "G0_CHECKPOINT":
        return _render_g0_checkpoint(card)
    L: list[str] = []
    L.append("# OI-144 scope-key A/B — scorecard")
    L.append("")
    L.append(f"**Governing gate definition: {card.get('gates_revision', GATES_REVISION)}**")
    L.append("")
    L.append(f"*Ship rule:* {card.get('ship_rule', '')}")
    L.append("")
    L.append(
        f"*generated* `{card['generated_at']}` · "
        f"*baseline arm* `{card['arms']['baseline']}` · "
        f"*treatment arm* `{card['arms']['treatment']}`"
    )
    L.append("")
    L.append(f"## Verdict: **{card['verdict']}**")
    L.append("")
    if card.get("warnings"):
        L.append("> ⚠ **Warnings**")
        for w in card["warnings"]:
            L.append(f"> - {w}")
        L.append("")
    L.append("| gate | verdict | headline |")
    L.append("|---|---|---|")
    headlines = {
        "G0": lambda x: f"reproduction {x['reproduction_repeats_in_band']}/"
        f"{len(x['v1_hard_counts'])} in band; {len(x.get('docs_below_control_ratio', []))} "
        f"doc(s) below the match reference "
        f"(diagnostic only); {x.get('pole_scoreable_rows')}/{x['n_rows']} rows "
        f"pole-scoreable; {len(x['unknown_doc_rows'])} unknown-doc row(s)",
        "G1": lambda x: f"GO fraction {x['go_fraction']:.3f} "
        f"({x['go_numerator']}/{x['n_rows_effective']}; inclusive "
        f"{x['inclusive_fraction']:.3f}), v1 {x['v1_clearance']:.3f}, "
        f"{len(x['caps_applied'])} cap(s), {len(x['e1_flagged_rows'])} E1-flagged",
        "G2": lambda x: ", ".join(
            f"{m} {d['arm_mean']:.4f} vs v1 {d['v1_mean']:.4f} "
            f"(reduction {'n/a' if d['reduction'] is None else format(d['reduction'], '.3f')})"
            for m, d in x["tier_a"].items()
        ),
        "G3": lambda x: x.get("note") or f"{x.get('derivable')}/{x.get('audited')} derivable",
        "G4": lambda x: f"{sum(1 for t in x['tiers'].values() if t['gated'])} gated tier(s), "
        f"{len(x['floor_crossings'])} floor crossing(s), "
        f"{len(x['floor_not_evaluable'])} not evaluable",
        "G5": lambda x: f"burden {x['arm_total_adjusted']} vs poisson upper "
        f"{x['total_threshold']:.2f} on v1 {x['v1_burden'].get('total')}",
    }
    for name in ("G0", "G1", "G2", "G3", "G4", "G5"):
        L.append(f"| {name} | **{g[name]['verdict']}** | {headlines[name](g[name])} |")
    L.append("")
    L.append(f"**Matching**: {_fmt(card.get('matching', {}))}")
    L.append("")
    L.append(f"**Doc-set reconciliation**: {_fmt(card.get('doc_set_reconciliation', {}))}")
    L.append("")

    # --- G0 ---
    L.append("### G0 — graft-reproduction precondition (D9)")
    L.append("")
    L += _kv_table(
        g["G0"],
        [
            "v1_hard_counts",
            "n_rows",
            "band",
            "reproduction_repeats_in_band",
            "reproduction_repeats_needed",
            "control_ratio_min",
            "control_degenerate_below",
            "surviving_ab_docs_diagnostic",
            "pole_scoreable_rows",
            "min_pole_scoreable",
            "rule_basis",
            "match_primitive",
        ],
    )
    L.append("")
    L += _g0_doc_table(card, g["G0"])
    if g["G0"]["unknown_doc_rows"]:
        L.append("")
        L.append("**Unknown-doc class-(a) rows** (input defect — never scoreable, NOT cleared):")
        for r in g["G0"]["unknown_doc_rows"]:
            L.append(f"- `{r.get('row_id')}` — doc `{r.get('doc_id')}`, family `{r.get('family')}`")
    for f in g["G0"]["failures"]:
        L.append(f"- ❌ {f}")
    if g["G0"]["verdict"] == "FAIL":
        L.append("")
        L.append(f"> ⛔ **{g['G0']['on_failure']}**")
    L.append("")

    # --- G1 ---
    L.append("### G1 — class-(a) hard clearance (primary)")
    L.append("")
    L += _kv_table(
        g["G1"],
        [
            "cleared_rows",
            "n_rows_effective",
            "n_rows_voided",
            "n_rows_unknown_doc",
            "go_numerator",
            "go_fraction",
            "inclusive_fraction",
            "bands",
            "band_before_caps",
            "v1_cleared_rows",
            "v1_clearance",
            "prompt_attributable",
            "arm_counts",
            "v1_counts",
            "arm_count_poisson_upper",
            "within_arm_spread",
            "cross_arm_separation",
            "e4_pass",
            "e1_audit_attested",
            "carrier_docs_voided",
            "family_carrier_docs",
        ],
    )
    if g["G1"]["caps_applied"]:
        L.append("")
        L.append("**Caps applied** (the band was lowered — stated per Rev-2):")
        for c in g["G1"]["caps_applied"]:
            L.append(f"- ⚠ {c}")
    if g["G1"]["e1_flagged_rows"]:
        L.append("")
        L.append(
            f"**{g['G1']['e1_flag_label']}** — evidence-§E1 COVID rows that 'cleared' with no "
            "audit attesting derivability. EXCLUDED from the GO numerator (a clearance there "
            "is otherwise a hallucinated age band on clinical dosing); shown here for the "
            "CONDITIONAL context:"
        )
        for r in g["G1"]["e1_flagged_rows"]:
            L.append(f"- `{r.get('row_id')}` — doc `{r.get('doc_id')}`, family `{r.get('family')}`")
    ga1 = g["G1"].get("graft_actionable") or {}
    if ga1.get("disclosure"):
        L.append("")
        L.append(f"⚠ {ga1['disclosure']}")
        L.append("")
        L.append(
            f"graft-actionable: token both poles {ga1.get('token_both_poles')}/"
            f"{ga1.get('n_rows')} · token ≥1 pole {ga1.get('token_at_least_one_pole')}/"
            f"{ga1.get('n_rows')} · ceiling "
            f"{ga1.get('prompt_attributable_ceiling_rows')}/{ga1.get('n_rows_effective')} "
            f"({(ga1.get('prompt_attributable_ceiling') or 0.0):.3f})"
        )
    L.append("")
    L.append(
        "**Per-family clearance table** (MANDATORY for both GO and CONDITIONAL — the owner "
        "decides a CONDITIONAL on it; `voided` counts POLE-COVERAGE voids):"
    )
    L.append("")
    L.append("| family | rows | voided | unknown-doc | cleared (arm) | cleared (v1) |")
    L.append("|---|---:|---:|---:|---:|---:|")
    for fam, f in card["families"].items():
        L.append(
            f"| {fam} | {f['rows']} | {f['voided']} | {f.get('unknown_doc', 0)} | "
            f"{f['cleared_arm']} | {f['cleared_v1']} |"
        )
    for f in g["G1"]["failures"]:
        L.append(f"- ❌ {f}")
    L.append("")

    # --- G2 ---
    L.append("### G2 — scope discipline (co-primary; Tier A gated, Tier B reported)")
    L.append("")
    L.append(f"*Rule:* {g['G2']['rule']}")
    L.append("")
    L.append(
        "| metric | v1 mean | arm mean | reduction | required | worst replicate | "
        "halving TARGET | cross | within | E4 | verdict |"
    )
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|")
    for m, d in g["G2"]["tier_a"].items():
        red = "n/a" if d["reduction"] is None else f"{d['reduction']:.3f}"
        worst_red = (
            "n/a"
            if d["worst_replicate_reduction"] is None
            else f"{d['worst_replicate_reduction']:.3f}"
        )
        L.append(
            f"| {m} | {d['v1_mean']:.4f} | {d['arm_mean']:.4f} | {red} | "
            f"{d['required_reduction']:.3f} | {d['worst_replicate']:.4f} ({worst_red}) | "
            f"{d['halving_target']:.4f} | {d['cross_arm_separation']:.4f} | "
            f"{d['within_arm_spread']:.4f} | {'PASS' if d['e4_pass'] else 'FAIL'} | "
            f"{d['verdict']} |"
        )
    L.append("")
    L.append(f"Tier B (never gated): {_fmt(g['G2']['tier_b']['metrics'])}")
    for f in g["G2"]["failures"]:
        L.append(f"- ❌ {f}")
    L.append("")

    # --- G3 ---
    L.append("### G3 — no invention (human/advisory audit)")
    L.append("")
    L += _kv_table(g["G3"], ["audited", "derivable", "protected_family_invention", "note"])
    L.append("")

    # --- G4 ---
    L.append("### G4 — regression vs the within-v1 noise floor")
    L.append("")
    for tier, t in g["G4"]["tiers"].items():
        L.append(f"**Tier {tier}** — {'GATED' if t['gated'] else 'reported only (not pooled)'}")
        L.append("")
        L.append("| metric | v1 mean | arm mean | Δ | SD_v1 | ε | threshold | verdict |")
        L.append("|---|---:|---:|---:|---:|---:|---:|---|")
        for m, r in t["metrics"].items():
            L.append(
                f"| {m} | {r['v1_mean']:.4f} | {r['arm_mean']:.4f} | {r['delta']:+.4f} | "
                f"{r['sd_v1']:.4f} | {r['epsilon']:.4f} | {r['threshold']:.4f} | {r['verdict']} |"
            )
        L.append("")
    L.append(
        f"Deployed absolute floors (PRIMARY, every doc and tier): "
        f"jv ≥ {FLOOR_JSON_VALIDITY_MIN}, CFR ≤ {FLOOR_CITATION_FAIL_MAX} — "
        f"{len(g['G4']['floor_crossings'])} crossing(s): {_fmt(g['G4']['floor_crossings'])}"
    )
    if g["G4"]["floor_not_evaluable"]:
        L.append("")
        L.append(
            "⚠ not evaluable (no v1 value for the metric — reported, NOT treated as a pass): "
            f"{_fmt(g['G4']['floor_not_evaluable'])}"
        )
    if g["G4"]["gold"]:
        L.append("")
        L.append("| GOST gold | v1 | arm | Δ | band | verdict |")
        L.append("|---|---:|---:|---:|---:|---|")
        for m, r in g["G4"]["gold"].items():
            L.append(
                f"| {m} | {r['v1']:.3f} | {r['arm']:.3f} | {r['delta']:+.3f} | "
                f"±{r['band']} | {r['verdict']} |"
            )
    if g["G4"].get("per_family_cfr"):
        L.append("")
        L.append("**Grounding (CFR) per class-(a) family** — report-only, Rev-2 watch item:")
        L.append("")
        L.append("| family | docs | v1 CFR | arm CFR | Δ |")
        L.append("|---|---|---:|---:|---:|")
        for fam, row in g["G4"]["per_family_cfr"].items():
            L.append(
                f"| {fam} | {', '.join(row.get('docs', []))} | {row.get('v1', 0.0):.4f} | "
                f"{row.get('arm', 0.0):.4f} | {row.get('delta', 0.0):+.4f} |"
            )
    for f in g["G4"]["failures"]:
        L.append(f"- ❌ {f}")
    L.append("")

    # --- G5 ---
    L.append("### G5 — total artifact burden (conversion is not elimination)")
    L.append("")
    L.append(
        "| burden | total | hard | scope_mismatch | requirement_gap | key-driven | value-driven |"
    )
    L.append("|---|---:|---:|---:|---:|---:|---:|")
    for label, b in (("v1", g["G5"]["v1_burden"]), ("arm", g["G5"]["arm_burden"])):
        L.append(
            f"| {label} | {b.get('total')} | {b.get('hard')} | {b.get('scope_mismatch')} | "
            f"{b.get('requirement_gap')} | {b.get('key_driven')} | {b.get('value_driven')} |"
        )
    L.append("")
    L += _kv_table(
        g["G5"],
        [
            "unhidden",
            "unhidden_note",
            "arm_total_adjusted",
            "total_threshold",
            "total_threshold_basis",
            "key_driven_threshold",
            "pooled_docs",
            "vocabulary_compliance",
            "g5_threshold_interpretation",
        ],
    )
    if g["G5"].get("unhidden_pairs"):
        L.append("")
        L.append("Unhidden pairs (auto-annotated SUPERSET — audit each; NOT gate-failing):")
        for pk in g["G5"]["unhidden_pairs"]:
            L.append(f"- `{pk[0]}` ↔ `{pk[1]}`")
    for f in g["G5"]["failures"]:
        L.append(f"- ❌ {f}")
    L.append("")
    wc = card.get("wall_clock") or {}
    L.append("### Cost — wall clock (REPORT-ONLY, never a gate)")
    L.append("")
    L.append("| run | wall clock (s) |")
    L.append("|---|---:|")
    for row in wc.get("per_run", []):
        L.append(f"| {row['run']} | {(row.get('wall_clock_s') or 0.0):.1f} |")
    ratio = wc.get("ratio")
    L.append("")
    L.append(
        f"baseline mean {(wc.get('baseline_mean_s') or 0.0):.1f}s · "
        f"treatment mean {(wc.get('treatment_mean_s') or 0.0):.1f}s · "
        f"ratio {'n/a' if ratio is None else format(ratio, '.2f')}× "
        f"(attention threshold {wc.get('attention_threshold')}×) — "
        f"{'⚠ FLAGGED to the owner' if wc.get('attention_flag') else 'within threshold'}"
    )
    L.append("")
    L.append("---")
    L.append("")
    L.append(
        "NO-GO on any safety gate is final for this arm; the per-family table above says "
        "which families a narrower revision could still claim. A G0 failure is "
        "INSTRUMENT_INVALID — a measurement re-plan for the owner, not a verdict on the "
        "prompt."
    )
    L.append("")
    return "\n".join(L)


def write_scorecard(card: Mapping, out_dir: Path | str) -> dict[str, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    jp, mp = out / "scorecard.json", out / "scorecard.md"
    jp.write_text(json.dumps(card, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    mp.write_text(render_markdown(card), encoding="utf-8")
    return {"json": jp, "md": mp}


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------
def _load_json(path: Path | str | None):
    if not path:
        return None
    with _open_text(Path(path)) as fh:
        return json.load(fh)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="OI-144 scope-key A/B scorer (plan Task 5)")
    ap.add_argument("--runs", nargs="+", required=True, help="driver JSONL file(s), .gz ok")
    ap.add_argument("--cf-baseline", required=True, help="cf-baseline.json (class-(a) rows)")
    ap.add_argument("--baseline-claims", required=True, help="abset export / {doc: [claims]}")
    ap.add_argument("--tiers", help="JSON {doc_id: 'A'|'B'|'C'}; else cf-baseline['tiers']")
    ap.add_argument("--arm", default="v1-scope")
    ap.add_argument("--baseline-arm", default="v1")
    ap.add_argument("--config", help="toml-shaped JSON passed to predict_pairs")
    ap.add_argument("--g3-audit", help="JSON {audited, derivable, protected_family_invention}")
    ap.add_argument("--gold-metrics", help="JSON {v1:{recall,precision}, arm:{...}}")
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    ap.add_argument(
        "--min-surviving-docs",
        type=int,
        default=G0_MIN_SURVIVING_DOCS,
        help="RETIRED as a gate (Rev 2.1) — the count is reported as a diagnostic only",
    )
    ap.add_argument("--min-pole-scoreable", type=int, default=G0_MIN_POLE_SCOREABLE)
    ap.add_argument(
        "--e1-audit-pass",
        action="store_true",
        help="attest that the 4 evidence-§E1 COVID rows' emitted scopes are derivable "
        "(without it a clearance there is flagged and excluded from the G1 GO numerator)",
    )
    ap.add_argument("--e1-audit", help="JSON {pass: true, ...} — file form of --e1-audit-pass")
    ap.add_argument(
        "--span-jaccard-min",
        type=float,
        default=None,
        help="opt-in instr. §3.6 span gate on graft matching (default OFF; the plan governs)",
    )
    ap.add_argument(
        "--fail-on-no-go",
        action="store_true",
        help="exit 1 on a NO-GO or INSTRUMENT_INVALID verdict",
    )
    args = ap.parse_args(argv)

    cf_baseline = _load_json(args.cf_baseline) or {}
    abset_raw = _load_json(args.baseline_claims) or {}
    baseline_claims = _normalise_baseline_claims(abset_raw)
    # Tier resolution, in order. The real cf-baseline has NO 'tiers' key, and the first
    # campaign invocation without --tiers silently scored ZERO docs; the abset's
    # documents[] rows carry 'tier', and an empty result is a hard error in score().
    tiers = (
        _load_json(args.tiers)
        if args.tiers
        else (cf_baseline.get("tiers") or tiers_from_abset(abset_raw))
    )

    card = score(
        load_runs(args.runs),
        cf_baseline,
        baseline_claims,
        tiers=tiers or {},
        arm=args.arm,
        baseline_arm=args.baseline_arm,
        config=_load_json(args.config),
        g3_audit=_load_json(args.g3_audit),
        gold_metrics=_load_json(args.gold_metrics),
        min_surviving_docs=args.min_surviving_docs,
        # the CLI may only RAISE the floor (owner: pole-scoreable >= max(20, flag))
        min_pole_scoreable=max(G0_MIN_POLE_SCOREABLE, args.min_pole_scoreable),
        span_jaccard_min=args.span_jaccard_min,
        e1_audit_pass=args.e1_audit_pass,
        e1_audit=_load_json(args.e1_audit),
        doc_labels=document_labels(abset_raw),
    )
    paths = write_scorecard(card, args.out_dir)
    for w in card.get("warnings", []):
        print(f"WARNING: {w}", file=sys.stderr)
    print(f"verdict: {card['verdict']}")
    for name in ("G0", "G1", "G2", "G3", "G4", "G5"):
        print(f"  {name}: {card['gates'][name]['verdict']}")
    print(f"wrote {paths['json']}")
    print(f"wrote {paths['md']}")
    if card.get("mode") == "G0_CHECKPOINT":
        print("mode: G0_CHECKPOINT (treatment arm not run; G1-G5 NOT-SCORED)")
    blocked = card["verdict"].startswith("NO-GO") or card["verdict"] == "INSTRUMENT_INVALID"
    return 1 if args.fail_on_no_go and blocked else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
