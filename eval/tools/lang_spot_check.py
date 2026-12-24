#!/usr/bin/env python3
"""E8 §A6.3 — the language silver spot check: the instrument behind `supported`.

The owner ruling of 2026-09-02 makes every Latin- and Cyrillic-script language canonical by
default and backs that trust with a CHANGE-TRIGGERED Fable-silver spot check which writes
ordinary ``km.strata_gates`` rows. This tool is that instrument:

    sample   draw one (source_type, language) cell's claims, deterministically and bounded
    machine  the deterministic leg: quote == canon[char_start:char_end], byte for byte
    score    merge the blind 2-of-3 Fable lanes and score recall_floor + precision with the W1 matcher
             (km.claims.fact_match policy S, tier 1) as a RANGE — rule spot-check-S-ranges-v2, REPORT-ONLY
             (owner ruling R-131-13; eval/packs/spot-check/PREREG-g8-w9-r2.txt)
    write-gates  hand the verdict to km.claims.spot_check.write_spot_check_rows — and REFUSE any
             report-only / unregistered-rule scores.json first (exit 2, no connection)

The protocol, the pre-registered demotion bar and the runbook live in
``docs/runbooks/language-spot-check.md``. Nothing here calls a model endpoint: the silver lanes
are Fable subagents dispatched by the operator, and their output is read from JSONL.

⚠ The demotion bar is the MATCHED EN CONTROL, never an absolute. A cell without a control is
refused rather than scored, and a cell with fewer than ``MIN_CELL_N`` on either denominator may
PASS but never FAIL.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from km.claims import fact_match as fm
from km.common.spanmap import read_canon_file

CANON_ROOT = Path("/srv/km/derived/canon")

#: The pre-registered tolerance (ruling R-2, session 64). NOT a tunable: changing it after a
#: sample is drawn is a plan revision, recorded as one.
PARITY_DELTA = 0.10
#: Below this on EITHER denominator a cell may PASS but never FAIL.
MIN_CELL_N = 150


#: The leg-2 normaliser (eval/tools/fable_silver_leg2_pipeline.py:65-66, D-IMPL-230). Pinned,
#: not re-invented: a token-containment matcher is inflection-sensitive and therefore
#: language-ASYMMETRIC, and a parity bar only cancels matcher bias when the matcher is
#: comparably lenient on both sides.
def _norm(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip().casefold()


# ---------------------------------------------------------------------------
# data
# ---------------------------------------------------------------------------


@dataclass
class SampledClaim:
    """One pipeline claim drawn into the sample, plus the canon text its span indexes into."""

    claim_id: str
    doc_id: str
    sha256: str
    chunk_id: str
    source_type: str
    kind: str
    language: str
    entity_surface: str
    attribute: str
    value_raw: str
    quote: str
    char_start: int
    char_end: int
    value_norm: Any = None
    canon: str = ""
    #: PROVENANCE (review M2). `language` is the label the sample REPRESENTS, which the `sample`
    #: subcommand overwrites with `--label`; these two say where the rows actually came from.
    #: `doc_language` is the `documents.language` the draw filtered on, `claim_language` the
    #: `claims.language` filter (None = unfiltered). A run whose label was ASSERTED rather than
    #: observed — `--label de` over `--claim-language und` — is a PILOT, and `write-gates`
    #: refuses it.
    doc_language: str = ""
    claim_language: str | None = None
    #: The CHUNK text the claim sits on, carried by the chunk-unit draw (`sample --unit chunk`) so
    #: `score` matches against the text the draw took, never a re-read. "" on claim-unit rows and on
    #: every pre-v2 file; `score` then takes the text from the lane pool.
    chunk_text: str = ""


@dataclass(frozen=True)
class SilverFact:
    """One Fable-silver label, in the leg-2 schema (D-IMPL-230)."""

    chunk_id: str
    entity_surface: str
    attribute: str
    value_raw: str
    quote: str = ""


@dataclass(frozen=True)
class MachineResult:
    total: int
    span_ok: int
    mismatches: list[dict]
    #: Set ONLY when span identity failed. A mismatch is an invariant-1 incident on this corpus
    #: — it stops the spot check and is filed as one; it is never scored as "this language
    #: extracts badly". None on every clean run, so `MachineResult(...) == MachineResult(...)`
    #: compares equal without the caller knowing about this field.
    halt_reason: str | None = None


@dataclass(frozen=True)
class ScoreResult:
    recall_floor: float
    precision: float
    n_claims: int = 0
    n_silver: int = 0


@dataclass
class CellComposition:
    """What the sample of one cell is made of — reported beside every reading."""

    n_claims: int = 0
    n_chunks: int = 0
    kind_mix: dict[str, int] = field(default_factory=dict)

    @property
    def claim_density(self) -> float:
        return (self.n_claims / self.n_chunks) if self.n_chunks else 0.0


# ---------------------------------------------------------------------------
# the machine leg
# ---------------------------------------------------------------------------


def span_check(rows: list[SampledClaim]) -> MachineResult:
    """``quote == canon[char_start:char_end]``, byte for byte, for every sampled claim.

    Span identity is invariant 1. A mismatch is an INCIDENT on this corpus, not a reading about
    the language, so the result carries a ``halt_reason`` and the caller stops.
    """
    mismatches: list[dict] = []
    ok = 0
    for row in rows:
        got = row.canon[row.char_start : row.char_end]
        if got == row.quote:
            ok += 1
        else:
            mismatches.append(
                {
                    "claim_id": row.claim_id,
                    "chunk_id": row.chunk_id,
                    "char_start": row.char_start,
                    "char_end": row.char_end,
                    "quote": row.quote,
                    "canon": got,
                }
            )
    halt = (
        "span identity failed — invariant 1 incident, not a language reading"
        if mismatches
        else None
    )
    return MachineResult(total=len(rows), span_ok=ok, mismatches=mismatches, halt_reason=halt)


# ---------------------------------------------------------------------------
# scoring — the W1 shared matcher, policy S (the W3 caller move, lane G8W3)
# ---------------------------------------------------------------------------
#
# The leg-2 `_matches` (normalised substring-either-way on value AND entity) is GONE: it was one of
# the exact-match-class sites session 108 found (OI-487, site E3), and fix-plan W3 moves this caller
# onto `km.claims.fact_match` (eval/reports/session-108/fixplan/PLAN.txt:182-200). Swapping the
# matcher CHANGES THE INSTRUMENT, so the scores carry a NEW rule id (`RULE_ID`) and the PREREG is
# eval/packs/spot-check/PREREG-g8-w9-r2.txt. Plan: eval/reports/session-131/d2p/PLAN-r5.txt
# section 3 (R1-R5); reference implementation: eval/reports/session-131/d2p/probes/s_instrument.py.
#
# * TIER 1 ONLY: no embedder (tier 2 abstains) and no judge (tier 3). B5 failed for German and was
#   never read for Spanish, so R-108-24 sends the reading to its fallback (2): RANGES.
# * Both sides enter by their QUOTE, located in the CHUNK text (claim char offsets index canon, so
#   they are never passed as spans).
# * Per ITEM the BEST verdict over the chunk's counterparts (MATCH > UNDECIDED > NO_MATCH): the
#   runbook's "confirmed by ANY pipeline claim on the same chunk" — one claim may confirm several
#   facts. Never `fact_match.align`'s one-to-one greedy alignment (PLAN-r5 R1, review r2 NIT-3).

#: The registered rule this tool now scores under (PREREG-g8-w9-r2).
RULE_ID = "spot-check-S-ranges-v2"
#: The owner rulings that make it REPORT-ONLY (R-131-13 "A, report only"; S117-Q125: no gate row
#: from a known-flawed matcher for all of Wave 9; R-116-33: silver readings report-only; R-108-9:
#: governing rows only after a pin; R-108-24: the ranges fallback).
RULINGS = ("R-131-13", "S117-Q125", "R-116-33", "R-108-9", "R-108-24")
#: rule id -> report-only. `write-gates` refuses a file scored under a rule NOT in this registry
#: (an absent rule id is a pre-v2 file, scored by the retired leg-2 matcher) and a file whose rule
#: is report-only HERE, whatever the file itself says (R5: report-only by MECHANISM).
RULE_REGISTRY: dict[str, bool] = {RULE_ID: True}
#: The range verdicts that are NO READING (PREREG C0 NO READING): the ends disagree, or a cell is
#: under-powered at either end (review g8w3 r1 MAJOR-2).
NO_READING_VERDICTS = frozenset({"INCONCLUSIVE", "UNDER_POWERED"})

#: The matcher: W1 fact_match policy S, read from the shipped policy.toml (its sha = the instrument).
MATCH_POLICY = fm.load_policies()["S"]
ENDS = ("lower", "upper")
_RANK = {"MATCH": 2, "UNDECIDED": 1, "NO_MATCH": 0}


def matcher_record() -> dict:
    """What scored the pairs — stamped into scores.json."""
    return {
        "module": "km.claims.fact_match",
        "policy_id": MATCH_POLICY.id,
        "policy_sha": MATCH_POLICY.sha256,
        "lexicon_sha": fm.load_lexicon().sha256,
        "embedder": None,
        "judge": None,
        "tiers": "tier 1 only",
    }


def silver_side(f: SilverFact) -> fm.Side:
    return fm.Side(
        f.entity_surface, f.attribute, f.value_raw, quote=f.quote or None, producer="silver"
    )


def claim_side(c: SampledClaim) -> fm.Side:
    return fm.Side(
        c.entity_surface, c.attribute, c.value_raw, quote=c.quote or None, producer="extractor"
    )


@dataclass(frozen=True)
class ChunkOutcome:
    """Per sampled chunk: the best verdict of each silver fact and of each SAMPLED claim on it."""

    chunk_id: str
    facts: tuple[str, ...]
    claims: tuple[str, ...]


def _pair(f: SilverFact, c: SampledClaim, text: str, cache: dict) -> str:
    """ONE policy-S verdict, silver fact first (the reference's argument order), memoised on the
    pair's full content + chunk (a pure memo: it can never change a verdict)."""
    key = (
        f.chunk_id,
        (f.entity_surface, f.attribute, f.value_raw, f.quote),
        (c.entity_surface, c.attribute, c.value_raw, c.quote),
    )
    v = cache.get(key)
    if v is None:
        v = fm.match_pair(
            silver_side(f),
            claim_side(c),
            policy=MATCH_POLICY,
            text=text,
            lexicon=fm.load_lexicon(),
        ).verdict
        cache[key] = v
    return v


def _best(verdicts) -> str:
    out = "NO_MATCH"
    for v in verdicts:
        if _RANK[v] > _RANK[out]:
            out = v
            if out == "MATCH":
                break
    return out


def item_outcomes(
    *,
    silver: list[SilverFact],
    claims: list[SampledClaim],
    sampled: list[SampledClaim],
    texts: dict[str, str],
    cache: dict | None = None,
) -> list[ChunkOutcome]:
    """Per sampled chunk (sorted by id): every silver fact's best verdict over the chunk's pipeline
    claims, and every sampled claim's best verdict over the chunk's silver facts."""
    cache = {} if cache is None else cache
    cbc: dict[str, list[SampledClaim]] = defaultdict(list)
    for c in claims:
        cbc[c.chunk_id].append(c)
    sbc: dict[str, list[SilverFact]] = defaultdict(list)
    for f in silver:
        sbc[f.chunk_id].append(f)
    smp: dict[str, list[SampledClaim]] = defaultdict(list)
    for s in sampled:
        smp[s.chunk_id].append(s)
    out: list[ChunkOutcome] = []
    for cid in sorted(smp):
        text = texts.get(cid)
        if text is None:
            raise ValueError(f"no chunk text for {cid}: the draw / lane pool must carry it")
        facts = sbc.get(cid, [])
        fv = tuple(_best(_pair(f, c, text, cache) for c in cbc.get(cid, [])) for f in facts)
        pv = tuple(_best(_pair(f, s, text, cache) for f in facts) for s in smp[cid])
        out.append(ChunkOutcome(chunk_id=cid, facts=fv, claims=pv))
    return out


def outcome_counts(outcomes: list[ChunkOutcome]) -> list[tuple[int, ...]]:
    """Per chunk: (facts MATCH, facts MATCH+UNDECIDED, facts, claims MATCH, claims MATCH+UNDECIDED,
    claims) — no text, no ids (the p09_counts.json row shape)."""
    rows: list[tuple[int, ...]] = []
    for o in outcomes:
        rows.append(
            (
                sum(v == "MATCH" for v in o.facts),
                sum(v != "NO_MATCH" for v in o.facts),
                len(o.facts),
                sum(v == "MATCH" for v in o.claims),
                sum(v != "NO_MATCH" for v in o.claims),
                len(o.claims),
            )
        )
    return rows


def end_reading(rows, end: str, estimator: str = "macro") -> ScoreResult:
    """One END of the range. Recall MACRO (the registered estimator, PLAN-r5 R4): the mean over
    chunks with >= 1 silver fact of the per-chunk matched share; ``micro`` = pooled, REPORT-ONLY.
    Precision is pooled in both: its unit, the sampled claim, is one per chunk under the chunk draw."""
    if end not in ENDS or estimator not in ("macro", "micro"):
        raise ValueError(f"end {end!r} / estimator {estimator!r}")
    fi, pi = (0, 3) if end == "lower" else (1, 4)
    fn = sum(r[2] for r in rows)
    pn = sum(r[5] for r in rows)
    if estimator == "macro":
        per = [r[fi] / r[2] for r in rows if r[2] > 0]
        rec = sum(per) / len(per) if per else 0.0
    else:
        rec = sum(r[fi] for r in rows) / fn if fn else 0.0
    prec = sum(r[pi] for r in rows) / pn if pn else 0.0
    return ScoreResult(recall_floor=rec, precision=prec, n_claims=pn, n_silver=fn)


@dataclass(frozen=True)
class ArmScore:
    """One arm's reading at both ends; ``*_micro`` is the pooled recall, REPORT-ONLY."""

    lower: ScoreResult
    upper: ScoreResult
    lower_micro: ScoreResult
    upper_micro: ScoreResult
    counts: tuple[tuple[int, ...], ...] = ()

    def end(self, end: str, estimator: str = "macro") -> ScoreResult:
        if estimator == "micro":
            return self.lower_micro if end == "lower" else self.upper_micro
        return self.lower if end == "lower" else self.upper


def arm_from_counts(rows) -> ArmScore:
    rows = tuple(tuple(int(x) for x in r) for r in rows)
    return ArmScore(
        lower=end_reading(rows, "lower"),
        upper=end_reading(rows, "upper"),
        lower_micro=end_reading(rows, "lower", "micro"),
        upper_micro=end_reading(rows, "upper", "micro"),
        counts=rows,
    )


def score(
    *,
    silver: list[SilverFact],
    claims: list[SampledClaim],
    sampled: list[SampledClaim],
    texts: dict[str, str],
    cache: dict | None = None,
) -> ArmScore:
    """Recall over the SILVER FACTS, precision over the SAMPLED CLAIMS, at both range ends.

    ``claims`` is every pipeline claim of the sampled chunks, not only the sampled ones: a sampled
    chunk carries ~41 claims, and scoring recall against the one sampled claim on it would read as
    catastrophic recall loss (review M11). Candidates share ``chunk_id``, never corpus-wide;
    ``texts`` maps chunk id -> the CHUNK text the draw / lane pool carried.
    """
    if not silver:
        raise ValueError(
            "empty silver set: a lane that produced no labels must not read as perfect recall"
        )
    outcomes = item_outcomes(
        silver=silver, claims=claims, sampled=sampled, texts=texts, cache=cache
    )
    return arm_from_counts(outcome_counts(outcomes))


# ---------------------------------------------------------------------------
# the pre-registered demotion rule
# ---------------------------------------------------------------------------


def gate_rows(
    *,
    language: str,
    per_cell: dict[str, ScoreResult],
    control: dict[str, ScoreResult],
    eval_run_id: str,
    delta: float = PARITY_DELTA,
    min_n: int = MIN_CELL_N,
    recall_only_delta: float | None = None,
) -> list[dict]:
    """The pre-registered bar, applied verbatim (ruling R-2, plus OI-342's dark second arm).

    A cell FAILS when both denominators are at least ``min_n`` AND either

    * **both-metrics arm** (ruling R-2): BOTH metrics are more than ``delta`` below the matched
      EN control; or
    * **recall-only arm** (owner ruling, 2026-09-11, OI-342): recall alone is more than
      ``recall_only_delta`` below the control. ``None`` — the shipped state — leaves this arm
      DARK; see :func:`km.common.lang.spot_check_recall_only_delta` for why.

    Both arms measure the shortfall from the CONTROL'S OWN READING, never from the other arm's
    bar: at control 0.70 a 0.15 arm draws its line at 0.55, not at (0.70 − 0.10) − 0.15.

    The row's ``threshold`` column carries ``control - delta`` — the number the both-metrics
    arm reads — and the control's raw reading, the arm delta and WHICH arm fired ride along as
    reporting-only keys, so a row can be audited against the rule that produced it.
    """
    rows: list[dict] = []
    for source_type, measured in sorted(per_cell.items()):
        if source_type not in control:
            raise ValueError(
                f"no EN control for cell {source_type!r}: the bar IS the control, so a cell "
                "without one cannot be scored at all (never against an absolute)"
            )
        en = control[source_type]
        powered = measured.n_claims >= min_n and measured.n_silver >= min_n
        fails_recall = measured.recall_floor < en.recall_floor - delta
        fails_precision = measured.precision < en.precision - delta
        # BOTH metrics, and only in a powered cell. One verdict for both rows: km.claims.strata
        # aggregates with bool_or, so writing a failing row for one metric alone would demote
        # the language on that metric alone — which is exactly what the rule forbids.
        #
        # The recall-only arm (OI-342) is a SECOND way into the same one-verdict-per-cell
        # decision, never a per-metric verdict: when it fires, BOTH rows still carry it.
        fails_recall_only = (
            recall_only_delta is not None
            and measured.recall_floor < en.recall_floor - recall_only_delta
        )
        both_metrics = fails_recall and fails_precision
        failing = powered and (both_metrics or fails_recall_only)
        # Which arm the verdict rests on — reported, so a FAILING row never has to be
        # re-derived from the readings to know which rule produced it. The both-metrics arm
        # wins the label when both fire: it is the one pinned since session 64.
        failing_arm = ("both-metrics" if both_metrics else "recall-only") if failing else None
        for metric, mine, theirs in (
            ("spot_check_recall_floor", measured.recall_floor, en.recall_floor),
            ("spot_check_precision", measured.precision, en.precision),
        ):
            rows.append(
                {
                    "source_type": source_type,
                    "language": language,
                    "stage": "extraction",
                    "metric": metric,
                    "measured": round(mine, 4),
                    "threshold": round(theirs - delta, 4),
                    "passing": not failing,
                    "eval_run_id": eval_run_id,
                    # reporting only — not columns; the report and the runbook carry them
                    "control": round(theirs, 4),
                    "n_claims": measured.n_claims,
                    "n_silver": measured.n_silver,
                    "under_powered": not powered,
                    "recall_only_delta": recall_only_delta,
                    "failing_arm": failing_arm,
                    # OI-342 (d): this METRIC is below its own bar while the CELL passes —
                    # R-2's conjunction structure, which is why a stored `passing = true` row
                    # may legitimately sit under its own threshold. It is a RENDERING fact, not
                    # a second verdict: `passing` is never split (OI-265), and nothing reads
                    # this key to decide anything.
                    "conjunction_pass": (not failing) and mine < theirs - delta,
                }
            )
    return rows


#: The keys `gate_rows` adds for the report but `km.strata_gates` has no COLUMN for. Since
#: migration 0041 they are not dropped: they are moved into the row's `evidence` jsonb.
_REPORTING_ONLY = (
    "control",
    "n_claims",
    "n_silver",
    "under_powered",
    "recall_only_delta",
    "failing_arm",
    "conjunction_pass",
    "end",
)

#: The subset of `_REPORTING_ONLY` that goes into `evidence` (OI-192 / D-IMPL-240 A4-3).
#:
#: The ruling puts an `n >= 150` condition on BOTH instruments, and until 0041 this tool
#: DROPPED its denominators before the write — so no spot-check row already in `km` can be
#: audited against its own power condition at all. `evidence` fixes that going forward, and
#: `under_powered` rides along because it is the verdict those denominators produced.
#: `recall_only_delta` / `failing_arm` join them (OI-342): a row written while the arm is DARK
#: records `null` on both, which is the durable evidence that the arm was NOT in force when the
#: verdict was taken. Without them a later armed run and an earlier dark one are indistinguishable
#: in the table.
_EVIDENCE_KEYS = (
    "n_claims",
    "n_silver",
    "control",
    "under_powered",
    "recall_only_delta",
    "failing_arm",
    # OI-342 (d): the CONJUNCTION fact — this metric is under its own bar while the CELL
    # passes. Carried so a reader of the table can see R-2's structure without re-deriving it,
    # and so `km strata show` can render `lit-conjunction` from the row rather than from a
    # comparison it would have to repeat.
    "conjunction_pass",
    # the range END a row was read at (rule spot-check-S-ranges-v2; review g8w3 r1 MINOR-2)
    "end",
)


def to_gate_row(row: dict) -> dict:
    """One `gate_rows` verdict row as `km.claims.spot_check` wants it: real columns, plus the
    reporting-only keys folded into `evidence` rather than thrown away."""
    out = {k: v for k, v in row.items() if k not in _REPORTING_ONLY}
    evidence = dict(out.get("evidence") or {})
    evidence.update({k: row[k] for k in _EVIDENCE_KEYS if k in row})
    out["evidence"] = evidence
    return out


def strip_reporting_keys(rows: list[dict]) -> list[dict]:
    """Kept under its historical name (three call sites + tests); it no longer STRIPS the
    denominators, it relocates them into `evidence` — see :func:`to_gate_row`."""
    return [to_gate_row(r) for r in rows]


def range_verdicts(
    *,
    language: str,
    per_cell: dict[str, ArmScore],
    control: dict[str, ArmScore],
    eval_run_id: str,
    recall_only_delta: float | None,
    estimator: str = "macro",
) -> dict:
    """The RANGE rule (R-108-24 fallback (2); PLAN-r5 R2): :func:`gate_rows`, unchanged, runs at
    each end (LOWER = MATCH only, UPPER = MATCH + UNDECIDED). Per cell: PASS when both ends PASS,
    FAIL when both FAIL, otherwise INCONCLUSIVE; a cell UNDER-POWERED at either end (a denominator
    below MIN_CELL_N) reads UNDER_POWERED. Both are NO READING. A range verdict is invariant to how
    any UNDECIDED pair would resolve. Every end row carries its ``end``."""
    # review g8w3 r1 MAJOR-2: `gate_rows` PASSES an under-powered cell (`failing = powered and ...`),
    # which is right for a write path that carries `under_powered` as evidence, but a range verdict
    # read from `passing` alone would print PASS for it. An under-powered cell is NO READING here.
    ends: dict[str, list[dict]] = {}
    for end in ENDS:
        rows = gate_rows(
            language=language,
            per_cell={st: a.end(end, estimator) for st, a in per_cell.items()},
            control={st: a.end(end, estimator) for st, a in control.items()},
            eval_run_id=eval_run_id,
            recall_only_delta=recall_only_delta,
        )
        ends[end] = [{**r, "end": end} for r in rows]
    verdict: dict[str, str] = {}
    for st in sorted(per_cell):
        if any(r["under_powered"] for end in ENDS for r in ends[end] if r["source_type"] == st):
            verdict[st] = "UNDER_POWERED"
            continue
        passing = {all(r["passing"] for r in ends[end] if r["source_type"] == st) for end in ENDS}
        verdict[st] = "INCONCLUSIVE" if len(passing) > 1 else ("PASS" if passing.pop() else "FAIL")
    return {"estimator": estimator, "ends": ends, "verdict": verdict}


# ---------------------------------------------------------------------------
# provenance — what the sample IS, carried into scores.json (review M2)
# ---------------------------------------------------------------------------


def sample_provenance(rows: list[SampledClaim]) -> dict:
    """Where a sample's rows actually came from, as SETS so a merged file cannot hide a mix.

    `SampledClaim.language` is the label the sample REPRESENTS — `sample --label` overwrites it,
    which is how the German PILOT drew `--claim-language und` claims out of German documents and
    stamped every row `de`. Without this block the only surviving record of that was
    `sample.log`, and `scores.json` read exactly like an authoritative run.
    """
    return {
        "label": sorted({r.language for r in rows}),
        "doc_language": sorted({r.doc_language for r in rows}),
        "claim_language": sorted({r.claim_language or "" for r in rows}),
    }


def assert_recall_only_delta_wired(rows: list[dict], delta: float | None) -> None:
    """Every verdict row records the SAME arm delta `score` resolved. Raises otherwise.

    The non-model mechanism behind "the arm is on" (review r1 MINOR 4). Without it, a refactor
    that drops the ``recall_only_delta=`` keyword from :func:`gate_rows`'s call site leaves every
    test in this file passing, ``scores.json`` carrying ``recall_only_delta: 0.20`` at the TOP
    level (stamped separately) and every ``would_write`` row carrying ``null`` — the arm silently
    never fires while km.toml says it is on. That is exactly the failure mode
    :func:`km.common.lang.spot_check_recall_only_delta`'s range refusal exists to prevent, and it
    has to be closed on the WIRING as well as on the value.
    """
    bad = sorted(
        {repr(r.get("recall_only_delta")) for r in rows if r.get("recall_only_delta") != delta}
    )
    if bad:
        raise ValueError(
            f"the recall-only arm delta resolved to {delta!r} but verdict rows carry {bad}: the "
            "arm km.toml declares is not the arm the rows were scored under. This is a wiring "
            "defect (a dropped `recall_only_delta=` at the gate_rows call site), not a reading."
        )


def write_gates_refusal(scores: dict) -> str | None:
    """Why these scores must NOT be written as gate rows — or None if they may be.

    The bar is that the sample's label was OBSERVED, not asserted:

    * no `provenance` block (a pre-M2 scores.json, or a hand-edited one) — unprovable, refused;
    * a `--claim-language` filter was used — the rows' stored language is that filter's value,
      not the label, so the reading is about a different population than the row claims;
    * `doc_language != label` — the label was supplied by `--label`, not observed.

    The pilot fails all three. This is the non-model mechanism D-IMPL-191 requires in place of
    the runbook sentence "the pilot must never be followed by write-gates"; the SRC-side
    population refusal (`km.claims.spot_check.write_spot_check_rows`) is the second layer.

    FIRST, the rule (R5, REPORT-ONLY BY MECHANISM — owner ruling R-131-13 "A, report only",
    eval/reports/session-131/owner-rulings.txt:64-66; S117-Q125): a file marked ``report_only``, a
    file whose ``rule_id`` is not in :data:`RULE_REGISTRY` (an ABSENT id = a pre-v2 file scored by
    the retired leg-2 matcher, OI-487 E3) and a file scored under a rule the registry holds
    report-only are refused, whatever else they carry.
    """
    if scores.get("report_only") is True:
        return (
            "scores.json is marked report_only: it was scored under a report-only rule "
            f"({scores.get('rule_id')!r}; rulings {', '.join(RULINGS)}) and no gate row may be "
            'written from it (R-131-13 "A, report only"; S117-Q125).'
        )
    rule = scores.get("rule_id")
    if not isinstance(rule, str) or rule not in RULE_REGISTRY:
        return (
            f"scores.json carries rule_id {rule!r}, which is not a registered rule "
            f"({sorted(RULE_REGISTRY)}): an absent id is a pre-v2 file scored by the retired "
            "leg-2 matcher (OI-487 E3), any other is unknown to this tool."
        )
    if RULE_REGISTRY[rule]:
        return (
            f'rule {rule!r} is REPORT-ONLY by ruling (R-131-13 "A, report only"; S117-Q125; '
            "R-116-33; R-108-9): no gate row is written from it, whatever the file's own "
            "report_only flag says."
        )
    prov = scores.get("provenance")
    if not isinstance(prov, dict) or not any(prov.get("doc_language") or []):
        return (
            "scores.json carries no sample provenance (no `provenance.doc_language`): it was "
            "produced before the provenance record existed, or from a sample drawn without it. "
            "Re-draw the sample and re-score before writing gate rows."
        )
    claim_languages = [c for c in (prov.get("claim_language") or []) if c]
    if claim_languages:
        return (
            f"the sample was drawn with --claim-language {claim_languages}: its rows are claims "
            f"labelled {claim_languages}, not {prov.get('label')}, so the reading is about a "
            "different population than the gate row would assert. This is a PILOT."
        )
    if sorted(prov.get("label") or []) != sorted(prov.get("doc_language") or []):
        return (
            f"the sample label {prov.get('label')} was supplied by --label and does not match "
            f"the observed document language {prov.get('doc_language')}: the reading is not "
            "about the language the gate row would name."
        )
    # The recall-only arm's δ must still be the one the verdict was taken under (review r1
    # NOTE 11). `score` takes the verdict; `write-gates` only transcribes it — so editing
    # km.toml and re-writing an OLD scores.json would stamp rows with a rule that never scored
    # them.
    #
    # ⚠ LEGACY is "the key is at the top level AND in no row" (re-review NEW-2). The δ that
    # actually reaches `km.strata_gates.evidence` comes from the ROWS (`to_gate_row` /
    # `_EVIDENCE_KEYS`), not from the top-level stamp, so a carve-out keyed on the top level
    # alone let a hand-edited or spliced file — no key at the top, rows carrying 0.15 under a
    # live 0.20 — write the wrong δ into evidence. `assert_recall_only_delta_wired` is the same
    # rule `score` applies to its own output; here it is applied to the FILE, which is the thing
    # `write-gates` actually transcribes.
    rows = scores.get("would_write") or []
    has_top = "recall_only_delta" in scores
    has_row = any("recall_only_delta" in r for r in rows)
    if has_top or has_row:
        from km.common.lang import spot_check_recall_only_delta

        live = spot_check_recall_only_delta()
        if has_top and scores["recall_only_delta"] != live:
            return (
                f"scores.json was scored with the recall-only arm at "
                f"{scores['recall_only_delta']!r} but "
                f"[languages].spot_check_recall_only_delta now reads {live!r}. `score` takes the "
                "verdict and `write-gates` only transcribes it, so writing these rows would "
                "stamp them with a rule that never scored them. Re-score, or restore the delta."
            )
        try:
            assert_recall_only_delta_wired(rows, live)
        except ValueError as exc:
            return (
                f"{exc} (read from scores.json's `would_write`, which is what `write-gates` "
                "transcribes into km.strata_gates.evidence — the top-level stamp is not)"
            )
    return None


# ---------------------------------------------------------------------------
# I/O
# ---------------------------------------------------------------------------


def _read_jsonl(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def load_sample(path: Path, *, with_canon: bool = True) -> list[SampledClaim]:
    rows = [SampledClaim(**r) for r in _read_jsonl(path)]
    if with_canon:
        cache: dict[str, str] = {}
        for row in rows:
            if row.canon:
                continue
            if row.sha256 not in cache:
                cache[row.sha256] = read_canon_file(CANON_ROOT / f"{row.sha256}.txt")  # OI-641
            row.canon = cache[row.sha256]
    return rows


def load_chunk_texts(pools: list[Path], rows: list[SampledClaim] | None = None) -> dict[str, str]:
    """chunk id -> chunk text, from lane-pool JSONL files and the rows' own ``chunk_text``.

    Two sources disagreeing on one chunk REFUSE (``SystemExit``): the matcher must read the text the
    raters saw, and a silent last-wins would hide a pool built from a different store."""
    out: dict[str, str] = {}

    def _put(cid: str, text: str, where: str) -> None:
        if cid in out and out[cid] != text:
            raise SystemExit(f"chunk {cid}: two different texts ({where}) — refusing to guess")
        out[cid] = text

    for path in pools:
        for r in _read_jsonl(path):
            _put(str(r["chunk_id"]), str(r["text"]), str(path))
    for row in rows or []:
        if row.chunk_text:
            _put(row.chunk_id, row.chunk_text, "sample row")
    return out


def composition(rows: list[SampledClaim]) -> CellComposition:
    return CellComposition(
        n_claims=len(rows),
        n_chunks=len({r.chunk_id for r in rows}),
        kind_mix=dict(sorted(Counter(r.kind for r in rows).items())),
    )


# ---------------------------------------------------------------------------
# the sampler
# ---------------------------------------------------------------------------

#: Bounded, deterministic and INDEX-BACKED through `documents.language`: there is no index on
#: `claims.language` (live indexes on km.claims, verified 2026-09-02: pkey, advisory_reason,
#: attribute_live, chunk, cluster, contradiction, doc, entity, superseded_by), so
#: `WHERE c.language = :lang` alone is a sequential scan of ~187k claims. Routing through the
#: document uses `claims_doc_idx` and is also the right question: the sample is of a LANGUAGE'S
#: DOCUMENTS. `ORDER BY md5(claim_id::text)` makes the draw deterministic and independent of
#: physical order. Run inside `SET LOCAL statement_timeout` (see `_sample`), touching no vector
#: column (OI-201).
_SAMPLE_SQL = """
    SELECT c.claim_id, c.doc_id, d.sha256, c.chunk_id, c.source_type::text AS source_type,
           ch.kind, c.language, c.entity_surface, c.attribute_surface AS attribute,
           c.value_raw, c.quote, c.char_start, c.char_end, c.value_norm
      FROM km.documents d
      JOIN km.claims c USING (doc_id)
      JOIN km.chunks ch ON ch.chunk_id = c.chunk_id
     WHERE d.language = :doc_language
       AND d.status IN ('active', 'degraded')
       AND c.source_type = CAST(:source_type AS km.source_type)
       AND c.superseded_by IS NULL
       AND (CAST(:claim_language AS text) IS NULL OR c.language = CAST(:claim_language AS text))
     ORDER BY md5(c.claim_id::text)
     LIMIT :n
"""


def _rows_to_sample(
    rows, label: str, *, doc_language: str = "", claim_language: str | None = None
) -> list[SampledClaim]:
    out: list[SampledClaim] = []
    for r in rows:
        m = r._mapping
        out.append(
            SampledClaim(
                claim_id=str(m["claim_id"]),
                doc_id=str(m["doc_id"]),
                sha256=str(m["sha256"]),
                chunk_id=str(m["chunk_id"]),
                source_type=str(m["source_type"]),
                kind=str(m["kind"]),
                language=label,
                entity_surface=m["entity_surface"] or "",
                attribute=m["attribute"] or "",
                value_raw=m["value_raw"] or "",
                quote=m["quote"] or "",
                char_start=int(m["char_start"]),
                char_end=int(m["char_end"]),
                value_norm=m["value_norm"],
                doc_language=doc_language,
                claim_language=claim_language,
            )
        )
    return out


def _match_kind_mix(pool: list[SampledClaim], reference: list[SampledClaim]) -> list[SampledClaim]:
    """Resample ``pool`` to the ``chunks.kind`` MIX of ``reference`` (review M11).

    German is 26 % table chunks against 16 % for EN html, and table claims score differently
    from prose ones under any matcher, so an unmatched control measures the kind mix as much as
    the language. Refuses rather than silently truncating when a kind is short.
    """
    want = Counter(r.kind for r in reference)
    have: dict[str, list[SampledClaim]] = defaultdict(list)
    for r in pool:
        have[r.kind].append(r)
    short = {k: (n, len(have.get(k, []))) for k, n in want.items() if len(have.get(k, [])) < n}
    if short:
        raise SystemExit(
            f"control pool is short on kinds {short} (want, have) — draw a larger --n rather "
            "than silently measuring a different kind mix than the sample's"
        )
    out: list[SampledClaim] = []
    for kind, n in sorted(want.items()):
        out.extend(have[kind][:n])
    return out


# ---------------------------------------------------------------------------
# the CHUNK-unit draw (PLAN-r5 R3; the runbook's "chunk-keyed sampler" pre-registration change)
# ---------------------------------------------------------------------------

#: FIT = the chunk's language IS the label, >= this many characters, NOT a drop marker.
FIT_MIN_CHARS = 200
#: The registered draw (PREREG-g8-w9-r2): K chunks per arm, per-document cap = 20 % of K.
DEFAULT_K = 400
DEFAULT_CAP_SHARE = 0.2
DEFAULT_SEED = "g8-w9-r2"

#: The FIT chunks of one cell that carry >= 1 sampleable claim. Ids only — no text, no vector column
#: (OI-201); ordering is done in Python by the seeded md5, so the SQL sorts nothing. Routed through
#: `documents.language` like `_SAMPLE_SQL`; `NOT ch.graphic_dropped` keeps drop markers out
#: (OI-323 / D-IMPL-272: a marker is a canon record, never a unit).
_FIT_CHUNKS_SQL = """
    SELECT ch.chunk_id::text AS chunk_id, ch.doc_id::text AS doc_id, ch.kind
      FROM km.documents d
      JOIN km.chunks ch ON ch.doc_id = d.doc_id
     WHERE d.language = :doc_language
       AND d.status IN ('active', 'degraded')
       AND ch.language = :label
       AND length(ch.text) >= :min_chars
       AND NOT ch.graphic_dropped
       AND EXISTS (
             SELECT 1 FROM km.claims c
              WHERE c.chunk_id = ch.chunk_id
                AND c.source_type = CAST(:source_type AS km.source_type)
                AND c.superseded_by IS NULL
                AND (CAST(:claim_language AS text) IS NULL
                     OR c.language = CAST(:claim_language AS text)))
"""

#: The sampleable claims of the DRAWN chunks (index-backed on claims.chunk_id); the chunk text is
#: read once per chunk by `_CHUNK_TEXT_SQL`, never repeated per claim.
_DRAWN_CLAIMS_SQL = """
    SELECT c.claim_id, c.doc_id, d.sha256, c.chunk_id, c.source_type::text AS source_type,
           ch.kind, c.language, c.entity_surface, c.attribute_surface AS attribute,
           c.value_raw, c.quote, c.char_start, c.char_end, c.value_norm
      FROM km.claims c
      JOIN km.documents d USING (doc_id)
      JOIN km.chunks ch ON ch.chunk_id = c.chunk_id
     WHERE c.chunk_id = ANY(CAST(:ids AS uuid[]))
       AND c.source_type = CAST(:source_type AS km.source_type)
       AND c.superseded_by IS NULL
       AND (CAST(:claim_language AS text) IS NULL OR c.language = CAST(:claim_language AS text))
"""

_CHUNK_TEXT_SQL = """
    SELECT ch.chunk_id::text AS chunk_id, ch.text
      FROM km.chunks ch
     WHERE ch.chunk_id = ANY(CAST(:ids AS uuid[]))
"""


@dataclass(frozen=True)
class ChunkCandidate:
    chunk_id: str
    doc_id: str
    kind: str


def seeded_md5(seed: str, key: str) -> str:
    return hashlib.md5(f"{seed}:{key}".encode()).hexdigest()


def effective_k(k: int, want_kinds: dict[str, int] | None) -> int:
    """The K a draw actually targets: the --k argument, or under a kind-matched control the
    reference sample's size (its kind counts summed)."""
    return sum(want_kinds.values()) if want_kinds is not None else k


def draw_chunks(
    candidates: list[ChunkCandidate],
    *,
    k: int,
    cap_share: float,
    seed: str,
    want_kinds: dict[str, int] | None = None,
) -> list[ChunkCandidate]:
    """K chunks in seeded md5 order, at most ``int(k * cap_share)`` per document.

    With ``want_kinds`` (a kind-matched control, `--match-kind-mix`) each kind is filled to its
    count in the same order under the same cap, and a short kind REFUSES rather than silently
    measuring a different kind mix. Without it the draw may under-fill (the cap is never broken);
    the caller reports drawn vs requested and the power floor (`MIN_CELL_N`) does the rest."""
    k = effective_k(k, want_kinds)
    cap = int(k * cap_share)
    if cap < 1:
        raise SystemExit(f"per-document cap int({k} * {cap_share}) < 1")
    order = sorted(candidates, key=lambda c: (seeded_md5(seed, c.chunk_id), c.chunk_id))
    per_doc: Counter = Counter()
    per_kind: Counter = Counter()
    out: list[ChunkCandidate] = []
    for c in order:
        if len(out) >= k:
            break
        if per_doc[c.doc_id] >= cap:
            continue
        if want_kinds is not None and per_kind[c.kind] >= want_kinds.get(c.kind, 0):
            continue
        out.append(c)
        per_doc[c.doc_id] += 1
        per_kind[c.kind] += 1
    if want_kinds is not None:
        short = {
            kind: (n, per_kind[kind])
            for kind, n in sorted(want_kinds.items())
            if per_kind[kind] < n
        }
        if short:
            raise SystemExit(
                f"control pool is short on kinds {short} (want, have) under the per-document cap "
                f"{cap} — the control cannot match the sample's kind mix"
            )
    return out


def pick_claim(rows: list[SampledClaim], *, seed: str) -> SampledClaim:
    """ONE seeded claim of a chunk (min seeded md5 of the claim id)."""
    return min(rows, key=lambda r: (seeded_md5(seed, r.claim_id), r.claim_id))


def _sample_chunks(conn, args: argparse.Namespace) -> list[SampledClaim]:
    """The chunk-unit draw on an open connection (the caller owns the transaction + timeout)."""
    from sqlalchemy import text

    reference = (
        load_sample(Path(args.match_kind_mix), with_canon=False) if args.match_kind_mix else None
    )
    want = dict(Counter(r.kind for r in reference)) if reference is not None else None
    params = {
        "doc_language": args.doc_language,
        "label": args.label,
        "min_chars": FIT_MIN_CHARS,
        "source_type": args.source_type,
        "claim_language": args.claim_language,
    }
    cands = [
        ChunkCandidate(
            str(r._mapping["chunk_id"]), str(r._mapping["doc_id"]), str(r._mapping["kind"])
        )
        for r in conn.execute(text(_FIT_CHUNKS_SQL), params).all()
    ]
    drawn = draw_chunks(
        cands, k=args.k, cap_share=args.per_doc_cap_share, seed=args.seed, want_kinds=want
    )
    ids = [c.chunk_id for c in drawn]
    claim_rows = conn.execute(
        text(_DRAWN_CLAIMS_SQL),
        {"ids": ids, "source_type": args.source_type, "claim_language": args.claim_language},
    ).all()
    texts = {
        str(r._mapping["chunk_id"]): str(r._mapping["text"])
        for r in conn.execute(text(_CHUNK_TEXT_SQL), {"ids": ids}).all()
    }
    by_chunk: dict[str, list[SampledClaim]] = defaultdict(list)
    for row in _rows_to_sample(
        claim_rows,
        args.label,
        doc_language=args.doc_language,
        claim_language=args.claim_language,
    ):
        by_chunk[row.chunk_id].append(row)
    out: list[SampledClaim] = []
    for c in drawn:
        picked = pick_claim(by_chunk[c.chunk_id], seed=args.seed)
        picked.chunk_text = texts[c.chunk_id]
        out.append(picked)
    return out


def _sample(args: argparse.Namespace) -> int:
    from sqlalchemy import text

    from km.common.config import driver_dsn
    from km.common.db import get_engine

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    if args.unit == "chunk":
        engine = get_engine()
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '60s'"))
            conn.execute(text("SET LOCAL work_mem = '32MB'"))
            sample = _sample_chunks(conn, args)
        _write_jsonl(Path(args.out), [asdict(r) for r in sample])
        comp = composition(sample)
        per_doc = Counter(r.doc_id for r in sample)
        want = (
            dict(Counter(r.kind for r in load_sample(Path(args.match_kind_mix), with_canon=False)))
            if args.match_kind_mix
            else None
        )
        k_eff = effective_k(args.k, want)
        print(
            json.dumps(
                {
                    "unit": "chunk",
                    "label": args.label,
                    "doc_language": args.doc_language,
                    "claim_language": args.claim_language,
                    "source_type": args.source_type,
                    "requested_k": k_eff,
                    "k_argument": args.k,
                    "per_doc_cap": int(k_eff * args.per_doc_cap_share),
                    "seed": args.seed,
                    "drawn": comp.n_claims,
                    "chunks": comp.n_chunks,
                    "max_per_doc": max(per_doc.values()) if per_doc else 0,
                    "fills": comp.n_chunks >= k_eff,
                    "kind_mix": comp.kind_mix,
                    "out": args.out,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    reference = (
        load_sample(Path(args.match_kind_mix), with_canon=False) if args.match_kind_mix else None
    )
    # A kind-matched control needs a wider pool to draw the mix from.
    limit = args.n * 8 if reference else args.n
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        conn.execute(text("SET LOCAL work_mem = '32MB'"))
        rows = conn.execute(
            text(_SAMPLE_SQL),
            {
                "doc_language": args.doc_language,
                "source_type": args.source_type,
                "claim_language": args.claim_language,
                "n": limit,
            },
        ).all()
    sample = _rows_to_sample(
        rows,
        args.label,
        doc_language=args.doc_language,
        claim_language=args.claim_language,
    )
    if reference is not None:
        sample = _match_kind_mix(sample, reference)
    _write_jsonl(Path(args.out), [asdict(r) for r in sample])
    comp = composition(sample)
    print(
        json.dumps(
            {
                "label": args.label,
                "doc_language": args.doc_language,
                "claim_language": args.claim_language,
                "source_type": args.source_type,
                "requested": args.n,
                "drawn": comp.n_claims,
                "chunks": comp.n_chunks,
                "kind_mix": comp.kind_mix,
                "claim_density": round(comp.claim_density, 2),
                "out": args.out,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def redact_mismatch(row: dict) -> dict:
    """A span mismatch WITHOUT the two verbatim corpus strings (review m7).

    `machine.json` is committed, and on a non-clean run each mismatch carries `quote` (the
    claim's span) and `canon` (what the canonical text actually holds there) — verbatim corpus
    content, which the same branch's `.gitignore` rule forbids for exactly this reason (NFR-1 /
    OI-15). The identity check is a byte comparison, so a hash + length settles "are these the
    same?" for the record, and the ids + offsets re-derive the strings on this host.
    """
    out = dict(row)
    for key in ("quote", "canon"):
        value = str(out.pop(key, "") or "")
        out[f"{key}_sha256"] = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
        out[f"{key}_len"] = len(value)
    return out


def _machine(args: argparse.Namespace) -> int:
    rows = load_sample(Path(args.sample))
    res = span_check(rows)
    persisted = asdict(res)
    persisted["mismatches"] = [redact_mismatch(m) for m in persisted["mismatches"]]
    persisted["redacted"] = "quote/canon replaced by sha256[:12] + length (NFR-1)"
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(persisted, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"total": res.total, "span_ok": res.span_ok, "halt": res.halt_reason}))
    return 1 if res.halt_reason else 0


def _chunk_claims(args: argparse.Namespace) -> int:
    """Every pipeline claim on the sampled chunks — the recall denominator's numerator side."""
    from sqlalchemy import text

    from km.common.db import get_engine

    sample = load_sample(Path(args.sample), with_canon=False)
    chunk_ids = sorted({r.chunk_id for r in sample})
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        rows = conn.execute(
            text(
                "SELECT c.claim_id, c.doc_id, d.sha256, c.chunk_id, c.source_type::text AS"
                " source_type, ch.kind, c.language, c.entity_surface,"
                " c.attribute_surface AS attribute, c.value_raw, c.quote, c.char_start,"
                " c.char_end, c.value_norm"
                "  FROM km.claims c JOIN km.documents d USING (doc_id)"
                "  JOIN km.chunks ch ON ch.chunk_id = c.chunk_id"
                " WHERE c.chunk_id = ANY(CAST(:ids AS uuid[])) AND c.superseded_by IS NULL"
            ),
            {"ids": chunk_ids},
        ).all()
    out = _rows_to_sample(
        rows,
        args.label,
        doc_language=sample[0].doc_language if sample else "",
        claim_language=sample[0].claim_language if sample else None,
    )
    _write_jsonl(Path(args.out), [asdict(r) for r in out])
    print(json.dumps({"chunks": len(chunk_ids), "claims": len(out), "out": args.out}))
    return 0


# ---------------------------------------------------------------------------
# lane merge + scoring
# ---------------------------------------------------------------------------


#: The only verdict words an auditing echo may carry (LANES.md "The three passes").
ECHO_VERDICTS = frozenset({"confirm", "reject"})


def _refuse_on_broken_coverage(p1: list[dict], p2: list[dict], p3: list[dict], *, key) -> None:
    """Refuse (``SystemExit``) when the echo re-join cannot be trusted (OI-487 lane Q2, E4).

    The merge re-joins an auditing pass's ECHO to the row it audits by an exact normalised key, and
    reads its verdict by keyword. Before this guard, an echo that RE-TYPED its fact, a verdict spelled
    ``confirmed``, or a row the auditor never echoed simply vanished from both recall denominators —
    silently. The leg-2 pipeline's ``cmd_merge`` already refuses on broken coverage; this is the same
    rule for the spot-check lanes. Counted and refused (never repaired):

    * ``orphan_echoes`` — an echo whose key matches no row of the pass it audits (pass-2 echoes vs
      pass-1 rows; pass-3 echoes vs pass-2 ADDITIONS);
    * ``unechoed`` — an audited row with no echo in the next pass;
    * ``bad_verdicts`` — an echo whose verdict is not exactly ``confirm``/``reject``
      (case- and whitespace-folded, the pinned leg-2 normaliser);
    * ``unclassifiable`` — a pass-2/3 row that is neither an echo (``verdict``) nor an addition.

    Contradicting echoes of ONE key are NOT refused: their documented rule (the fact drops) stands.
    """
    problems: dict[str, list[str]] = {
        "orphan_echoes": [],
        "unechoed": [],
        "bad_verdicts": [],
        "unclassifiable": [],
    }

    def _label(r: dict) -> str:
        return "|".join(str(x) for x in key(r))[:120]

    def _audit(audited: list[dict], later: list[dict], later_name: str) -> None:
        audited_keys = {key(r) for r in audited}
        echoes = [r for r in later if "verdict" in r and not r.get("added")]
        echoed_keys = {key(r) for r in echoes}
        for r in echoes:
            if key(r) not in audited_keys:
                problems["orphan_echoes"].append(f"{later_name}:{_label(r)}")
            if str(r.get("verdict", "")).strip().lower() not in ECHO_VERDICTS:
                problems["bad_verdicts"].append(f"{later_name}:{r.get('verdict')!r}")
        for r in audited:
            if key(r) not in echoed_keys:
                problems["unechoed"].append(f"{later_name}:{_label(r)}")

    _audit(p1, p2, "pass2")
    _audit([r for r in p2 if r.get("added")], p3, "pass3")
    for name, rows in (("pass2", p2), ("pass3", p3)):
        for r in rows:
            if "verdict" not in r and not r.get("added"):
                problems["unclassifiable"].append(f"{name}:{_label(r)}")
    bad = {k: v for k, v in problems.items() if v}
    if bad:
        summary = "; ".join(f"{k}={len(v)} (first: {v[0]})" for k, v in bad.items())
        raise SystemExit(f"spot-check merge refused — echo coverage broken: {summary}")


def merge_lanes(root: Path) -> list[SilverFact]:
    """The blind 2-of-3 rule: pass-1 items CONFIRMED by pass 2, plus pass-2 additions CONFIRMED
    by pass 3.

    The record shape is pinned (LANES.md "The three passes", runbook §4). A lane file is JSONL
    in the leg-2 label schema; an auditing pass ECHOES each row it audits with an extra
    ``"verdict": "confirm"|"reject"`` (and an optional ``"reason"``), and a pass-2 row that is a
    NEW fact carries ``"added": true`` instead. So:

    * a pass-1 row survives only when its pass-2 echo says ``confirm``;
    * a pass-2 row is an addition only when it carries ``added: true``, and it survives only when
      its pass-3 echo says ``confirm``;
    * a row with NO echo is a BROKEN COVERAGE and the merge REFUSES (OI-487 lane Q2, E4 — see
      :func:`_refuse_on_broken_coverage`); so do an orphaned echo, an unknown verdict word and an
      unclassifiable row. (Presence in the later file is not a verdict: before an earlier fix, an
      echoed ``reject`` counted as a confirmation.)

    Duplicate echoes of one key must agree: a key is confirmed only when every echo of it says
    ``confirm``, so a contradicting audit drops the fact rather than silently winning by order.
    """

    def _load(name: str) -> list[dict]:
        rows: list[dict] = []
        for path in sorted((root / name).glob("*.jsonl")) if (root / name).is_dir() else []:
            rows.extend(_read_jsonl(path))
        return rows

    def _fact(r: dict) -> SilverFact:
        return SilverFact(
            chunk_id=r["chunk_id"],
            entity_surface=r.get("entity_surface", ""),
            attribute=r.get("attribute", ""),
            value_raw=r.get("value_raw", ""),
            quote=r.get("quote", ""),
        )

    def _key(f: SilverFact) -> tuple[str, str, str, str]:
        return (f.chunk_id, _norm(f.entity_surface), _norm(f.attribute), _norm(f.value_raw))

    def _confirmed_keys(rows: list[dict]) -> set[tuple[str, str, str, str]]:
        """Keys whose echoes are present and unanimously ``confirm``."""
        seen: dict[tuple[str, str, str, str], bool] = {}
        for r in rows:
            if r.get("added"):  # an addition is a new fact, not a verdict on an earlier one
                continue
            if "verdict" not in r:
                continue
            k = _key(_fact(r))
            ok = str(r.get("verdict", "")).strip().lower() == "confirm"
            seen[k] = seen.get(k, True) and ok
        return {k for k, ok in seen.items() if ok}

    p1, p2, p3 = _load("pass1"), _load("pass2"), _load("pass3")
    _refuse_on_broken_coverage(p1, p2, p3, key=lambda r: _key(_fact(r)))
    ok2, ok3 = _confirmed_keys(p2), _confirmed_keys(p3)
    confirmed: dict[tuple[str, str, str, str], SilverFact] = {}
    for r in p1:
        f = _fact(r)
        if _key(f) in ok2:
            confirmed.setdefault(_key(f), f)
    for r in p2:  # pass-2 ADDITIONS, confirmed by pass 3
        if not r.get("added"):
            continue
        f = _fact(r)
        if _key(f) in ok3:
            confirmed.setdefault(_key(f), f)
    return list(confirmed.values())


def _score_cmd(args: argparse.Namespace) -> int:
    sample = load_sample(Path(args.sample), with_canon=False)
    parity = load_sample(Path(args.parity), with_canon=False)
    root = Path(args.lanes)
    silver_all = merge_lanes(root)
    sample_chunks = {r.chunk_id for r in sample}
    parity_chunks = {r.chunk_id for r in parity}
    silver_sample = [f for f in silver_all if f.chunk_id in sample_chunks]
    silver_parity = [f for f in silver_all if f.chunk_id in parity_chunks]

    claims_sample = (
        load_sample(Path(args.chunk_claims), with_canon=False) if args.chunk_claims else sample
    )
    claims_parity = (
        load_sample(Path(args.parity_chunk_claims), with_canon=False)
        if args.parity_chunk_claims
        else parity
    )
    # The CHUNK text policy S locates both quotes in: the draw's own rows (chunk-unit draw) and the
    # lane pool the raters labelled (default: every lane-pool*.jsonl in the lanes root).
    pools = (
        [Path(p) for p in args.lane_pool]
        if args.lane_pool
        else sorted(root.glob("lane-pool*.jsonl"))
    )
    texts = load_chunk_texts(pools, [*sample, *parity])

    lang_label = sample[0].language if sample else args.language
    cache: dict = {}
    per_cell = {
        st: score(
            silver=[f for f in silver_sample if f.chunk_id in {r.chunk_id for r in rows}],
            claims=[c for c in claims_sample if c.source_type == st],
            sampled=rows,
            texts=texts,
            cache=cache,
        )
        for st, rows in sorted(_by_source_type(sample).items())
    }
    control = {
        st: score(
            silver=[f for f in silver_parity if f.chunk_id in {r.chunk_id for r in rows}],
            claims=[c for c in claims_parity if c.source_type == st],
            sampled=rows,
            texts=texts,
            cache=cache,
        )
        for st, rows in sorted(_by_source_type(parity).items())
    }
    # The recall-only arm's delta is TOML-GOVERNED (OI-342). It is resolved HERE, once, and stamped
    # into scores.json, so the file records the rule it was scored under.
    from km.common.lang import spot_check_recall_only_delta

    recall_only_delta = spot_check_recall_only_delta()
    ranges, pooled = (
        range_verdicts(
            language=lang_label,
            per_cell=per_cell,
            control=control,
            eval_run_id=args.eval_run_id,
            recall_only_delta=recall_only_delta,
            estimator=est,
        )
        for est in ("macro", "micro")
    )
    for r in (ranges, pooled):
        for end in ENDS:
            assert_recall_only_delta_wired(r["ends"][end], recall_only_delta)

    def _reading(a: ArmScore, est: str) -> dict:
        return {end: asdict(a.end(end, est)) for end in ENDS}

    out = {
        "language": lang_label,
        # R5: REPORT-ONLY BY MECHANISM (R-131-13 "A, report only",
        # eval/reports/session-131/owner-rulings.txt:64-66). `write-gates` refuses this file.
        "report_only": RULE_REGISTRY[RULE_ID],
        "rule_id": RULE_ID,
        "rulings": list(RULINGS),
        "matcher": matcher_record(),
        "estimator": {"recall": "macro", "precision": "pooled", "report_only_recall": "micro"},
        "provenance": sample_provenance(sample),
        "control_provenance": sample_provenance(parity),
        "delta": PARITY_DELTA,
        "recall_only_delta": recall_only_delta,
        "min_cell_n": MIN_CELL_N,
        "sample": {
            st: asdict(composition(rows)) for st, rows in sorted(_by_source_type(sample).items())
        },
        "control_sample": {
            st: asdict(composition(rows)) for st, rows in sorted(_by_source_type(parity).items())
        },
        "readings": {st: _reading(a, "macro") for st, a in per_cell.items()},
        "control": {st: _reading(a, "macro") for st, a in control.items()},
        "ends": ranges["ends"],
        "range_verdict": ranges["verdict"],
        "report_only_pooled": {
            "estimator": "micro",
            "readings": {st: _reading(a, "micro") for st, a in per_cell.items()},
            "control": {st: _reading(a, "micro") for st, a in control.items()},
            "ends": pooled["ends"],
            "range_verdict": pooled["verdict"],
        },
        # nothing is transcribable: the rule is report-only (`write_gates_refusal` refuses first)
        "would_write": [],
        "wrote_nothing": True,
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _by_source_type(rows: list[SampledClaim]) -> dict[str, list[SampledClaim]]:
    out: dict[str, list[SampledClaim]] = defaultdict(list)
    for r in rows:
        out[r.source_type].append(r)
    return dict(out)


def _write_gates(args: argparse.Namespace) -> int:
    """Hand the verdict to the SRC write path, which owns the refusals and the sweep width."""
    from km.claims.spot_check import write_spot_check_rows
    from km.common.db import get_engine

    scores = json.loads(Path(args.scores).read_text(encoding="utf-8"))
    # BEFORE any database contact: a refusal must not depend on a live connection.
    refusal = write_gates_refusal(scores)
    if refusal is not None:
        print(f"REFUSED: {refusal}", file=sys.stderr)
        return 2
    rows = strip_reporting_keys(scores["would_write"])
    eval_run_id = rows[0]["eval_run_id"] if rows else args.eval_run_id
    rows = [{k: v for k, v in r.items() if k != "eval_run_id"} for r in rows]
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.begin() as conn:
        flips = write_spot_check_rows(conn, scores["language"], rows, eval_run_id=eval_run_id)
    print(json.dumps({"rows": len(rows), "flips": flips, "eval_run_id": eval_run_id}, indent=2))
    return 0


def _lane_pool(args: argparse.Namespace) -> int:
    """The blind lane input: the sampled CHUNKS of both samples, shuffled into ONE pool.

    Lanes receive chunk text + title / source_type / section_path and NOTHING else — never the
    persisted claims, never another lane's output, never which language is under test. The
    shuffle is deterministic (md5 of the chunk id) so the pool is reproducible and the split
    back into language / control is a lookup, not a guess.

    ⚠ Precision about the blind: a lane is not TOLD which language is under test, but it plainly
    reads the text and can see what language it is in. The shuffle removes the framing, not the
    fact — the parity reading is a control for the INSTRUMENT, not a clinical blind.
    """
    from sqlalchemy import text

    from km.common.db import get_engine

    chunk_ids: list[str] = []
    for path in args.sample:
        chunk_ids.extend(r.chunk_id for r in load_sample(Path(path), with_canon=False))
    chunk_ids = sorted(set(chunk_ids))
    from km.common.config import driver_dsn

    driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL statement_timeout = '60s'"))
        rows = conn.execute(
            text(
                "SELECT ch.chunk_id::text AS chunk_id, ch.kind, ch.section_path, ch.text,"
                "       d.filename AS title, d.source_type::text AS source_type"
                "  FROM km.chunks ch JOIN km.documents d USING (doc_id)"
                " WHERE ch.chunk_id = ANY(CAST(:ids AS uuid[]))"
            ),
            {"ids": chunk_ids},
        ).all()
    pool = [
        {
            "chunk_id": r._mapping["chunk_id"],
            "title": r._mapping["title"],
            "source_type": r._mapping["source_type"],
            "section_path": r._mapping["section_path"],
            "kind": r._mapping["kind"],
            "text": r._mapping["text"],
        }
        for r in rows
    ]
    pool.sort(key=lambda c: hashlib.md5(c["chunk_id"].encode()).hexdigest())
    _write_jsonl(Path(args.out), pool)
    print(json.dumps({"chunks": len(pool), "out": args.out}))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("sample", help="draw one cell's claims (or, --unit chunk, its chunks)")
    s.add_argument("--doc-language", required=True)
    s.add_argument("--claim-language", default=None)
    s.add_argument("--label", required=True, help="the language this sample REPRESENTS")
    s.add_argument("--source-type", required=True)
    s.add_argument(
        "--unit",
        choices=("claim", "chunk"),
        default="chunk",
        help="chunk (DEFAULT) = the registered PREREG-g8-w9-r2 draw (--k FIT chunks, one seeded "
        "claim each, per-document cap); claim = the history draw (--n claims), explicit flag only",
    )
    s.add_argument("--n", type=int, default=150, help="--unit claim: claims to draw")
    s.add_argument("--k", type=int, default=DEFAULT_K, help="--unit chunk: chunks to draw")
    s.add_argument("--per-doc-cap-share", type=float, default=DEFAULT_CAP_SHARE)
    s.add_argument("--seed", default=DEFAULT_SEED)
    s.add_argument("--match-kind-mix", default=None)
    s.add_argument("--out", required=True)
    s.set_defaults(fn=_sample)

    m = sub.add_parser("machine", help="the deterministic span-identity leg")
    m.add_argument("--sample", required=True)
    m.add_argument("--out", required=True)
    m.set_defaults(fn=_machine)

    c = sub.add_parser("chunk-claims", help="every pipeline claim of the sampled chunks")
    c.add_argument("--sample", required=True)
    c.add_argument("--label", default="")
    c.add_argument("--out", required=True)
    c.set_defaults(fn=_chunk_claims)

    sc = sub.add_parser("score", help="merge the lanes and score against the control")
    sc.add_argument("--sample", required=True)
    sc.add_argument("--parity", required=True)
    sc.add_argument("--lanes", required=True)
    sc.add_argument("--chunk-claims", default=None)
    sc.add_argument("--parity-chunk-claims", default=None)
    sc.add_argument("--language", default="")
    sc.add_argument(
        "--lane-pool",
        action="append",
        default=None,
        help="lane-pool JSONL carrying the chunk text (repeatable; default: the lanes root's "
        "lane-pool*.jsonl)",
    )
    sc.add_argument("--eval-run-id", required=True)
    sc.add_argument("--out", required=True)
    sc.set_defaults(fn=_score_cmd)

    lp = sub.add_parser("lane-pool", help="the shuffled, claim-free chunk pool the lanes label")
    lp.add_argument("--sample", action="append", required=True)
    lp.add_argument("--out", required=True)
    lp.set_defaults(fn=_lane_pool)

    w = sub.add_parser("write-gates", help="⚠ writes km.strata_gates — authoritative runs only")
    w.add_argument("--scores", required=True)
    w.add_argument("--eval-run-id", default="")
    w.set_defaults(fn=_write_gates)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.fn(args))


if __name__ == "__main__":
    sys.exit(main())
