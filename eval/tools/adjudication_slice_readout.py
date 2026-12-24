"""The 3k slice READOUT — pure-files analytics over the three arms' journaled streams.

Session-42 program step 3: `docs/plans/session-42/3k-slice-plan.md` §3 + the §6 governing
amendment (Fable pre-execution review, MF-3/MF-5), and D-IMPL-193's ratified gate rule 3.
The scoring runner (`adjudication_slice_run.py`) spends the GPU and journals everything;
THIS tool spends nothing and decides nothing new — it recomputes, from
``<config>/decisions.jsonl`` alone, every pre-declared number the certification decision
rests on, and prints each red flag beside the rule text that was frozen before any number
existed (scorer style — nothing movable after the fact).

Properties this file exists to keep:

* **Offline, deterministic, re-runnable.** No DB handle, no model call, no clock in any
  computed number. Same files in → same readout out. It reads the frozen manifest and the
  three decision streams; it writes only ``readout.md`` / ``readout.json`` /
  ``winner-vs-runnerup-disagreements.jsonl`` at the slice root — never into an arm dir.
* **The coverage number is recomputed, not copied.** MF-3 is applied here independently and
  then CROSS-CHECKED against the runner's own ``metrics.json``; a disagreement is a loud
  banner in both outputs, because two spellings of one formula silently diverging is the
  exact failure the frozen formula exists to prevent.
* **Nothing is chosen after the numbers.** The three red flags, their bars, the MF-5
  small-stratum guard, the disagreement denominator and the gate-rule-3 formula are module
  constants, printed verbatim next to the values they judge.
* **The orchestrator cannot miss a failure, and cannot confuse two of them.** Every outcome
  has its OWN exit code — a crash must never be readable as "a red flag fired":

  =====  ==================================================================================
  code   meaning
  =====  ==================================================================================
  ``0``  clean: no binding red flag, coverage gate PASS, recompute agrees with metrics.json
  ``1``  BLOCKING measurement result — a binding red flag FAILed and/or gate rule 3 FAILed
  ``2``  input problem — an unfinished arm, a stream scored against a different manifest, a
         malformed config/manifest/stream. Nothing was measured; nothing is claimed.
  ``3``  metrics.json MISMATCH — the independent recompute disagrees with the runner's own
         numbers. The tool declares BOTH unusable until resolved, so it must not exit 0.
  ``10`` unexpected crash (traceback printed). Never 1: a bug is not a measurement.
  =====  ==================================================================================

Usage::

    python eval/tools/adjudication_slice_readout.py                       # all defaults
    python eval/tools/adjudication_slice_readout.py --slice-dir <dir>

Pinned by ``tests/unit/eval_tools/test_adjudication_slice_readout.py`` against synthetic
streams — the fixtures exercise a red-flag fire, the small-stratum guard, both sides of the
coverage gate, the transition matrices and the metrics.json cross-check.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from adjudication_slice_run import (
    COVERAGE_FORMULA,
    DEFAULT_OUT,
    load_configs,
    sha256_file,
    validate_manifest,
)
from adjudication_verifier import OVERRIDE_LABEL as M5_LABEL

from km.claims.adjudication import verdict as V

# --------------------------------------------------------------------------- frozen rules
#: The two floors that did not exist before session 41. Red flag (b) is denominated on them.
NEW_FLOORS: tuple[str, ...] = ("M3_zero_claim_side_no_identity", M5_LABEL)

RULE_MERGE_RATE = (
    "RED FLAG (a) — confident-merge rate > 1.30 x the baseline arm's rate. The POOLED "
    "comparison is always binding; a per-stratum comparison is evaluated ONLY where the "
    "baseline arm holds >= 20 confident verdicts in that stratum (plan §6 MF-5, frozen "
    "2026-08-20 before any slice number existed)."
)
RULE_FLOOR_RATE = (
    "RED FLAG (b) — pooled NEW-floor fire rate > 25%. New floors = "
    f"{' + '.join(NEW_FLOORS)}; fires divided by the manifest row count (3,000)."
)
RULE_DISAGREEMENT = (
    "RED FLAG (c) — winner-vs-winner (winner vs runner-up) confident disagreement > 3% of "
    "confident verdicts. Denominator, declared here: pairs where BOTH arms returned a "
    "confident verdict (the stricter of the two readings); the either-confident rate is "
    "reported alongside for transparency but does not move the flag."
)
RULE_COVERAGE_GATE = (
    "GATE RULE 3 (D-IMPL-193, ratified) — the WINNER's slice coverage must be >= 0.75, "
    "measured label-free on the 3k slice. Coverage = " + COVERAGE_FORMULA + "."
)

MERGE_RATE_MULTIPLIER = 1.30
MIN_BASELINE_CONFIDENT_PER_STRATUM = 20
FLOOR_FIRE_BAR = 0.25
DISAGREEMENT_BAR = 0.03
COVERAGE_BAR = 0.75

#: Default arm roles (plan §2 + MF-6). The baseline is resolved from ``baseline = true``.
WINNER_ID = "f6-f2-m3-verifier-stack"
RUNNER_UP_ID = "f6-m3-verifier-stack"

# ---------------------------------------------------------------- the per-chunk metric
#: Measured live this session (5 s timeout, index-backed) — the DEV-ERA corpus.
OPEN_ENTITY_MERGE_ITEMS = 47_627
INGESTED_CHUNKS = 18_718
INGESTED_DOCS = 646
#: D-IMPL-193's Stage-B normalized inflow (1,130 chunks / 30 docs; 105.2 items/doc).
STEADY_ITEMS_PER_DOC = 105.2
STEADY_CHUNKS_PER_DOC = 37.7
#: Residue keep-split reach on the ACTUAL abstain population (D-IMPL-193; NOT the 70.8%
#: queue-wide figure). An abstain inside the reach never becomes a human item.
RESIDUE_REACH = 0.578

#: Where the dev-side coverage forecasts live (the P5 hypothesis check's other half).
DEFAULT_LOOP_DIR = Path("eval/reports/session-41/candidate-loop")
#: slice arm id -> the loop candidate whose dev coverage it is compared against.
DEV_ARM_FOR: dict[str, str] = {
    "baseline-production": "baseline-s40b",
    WINNER_ID: WINNER_ID,
    RUNNER_UP_ID: RUNNER_UP_ID,
}

ABSTAIN = V.ACTION_ABSTAIN
CONFIDENT_ACTIONS = (V.ACTION_MERGE, V.ACTION_REJECT)
MATRIX_ACTIONS = (V.ACTION_MERGE, V.ACTION_REJECT, ABSTAIN)


# --------------------------------------------------------------------------- loading
class SliceIncomplete(RuntimeError):
    """An arm has not finished. A readout over a half-written stream is a wrong readout."""


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not Path(path).exists():
        return []
    return [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def arm_paths(slice_dir: Path, config_id: str) -> dict[str, Path]:
    d = Path(slice_dir) / config_id
    return {
        "dir": d,
        "decisions": d / "decisions.jsonl",
        "firstpass": d / "decisions-firstpass.jsonl",
        "verifier": d / "decisions-verifier.jsonl",
        "metrics": d / "metrics.json",
        "journal": d / "run-journal.json",
    }


def assert_arms_complete(slice_dir: Path, config_ids: list[str], *, manifest_path: Path) -> None:
    """Every arm must have a decision stream AND a run-journal pinning THIS manifest.

    ``run-journal.json`` is written last, after the verifier rewrite and the metrics dump —
    it is the only on-disk fact that says "this arm finished". ``decisions.jsonl`` alone is
    an in-flight cursor: reading it mid-run would compute a coverage over a partial
    denominator and, for a verifier arm, over a stream whose demotions have not happened
    yet.

    Existence is not enough, though (review fix 1). The journal records the
    ``manifest_sha256`` the arm was SCORED against; if an arm dir survives a re-draw, or
    ``--manifest`` points at a different file, the readout would otherwise count the new
    manifest's rows as the denominator for the old manifest's records — silently, since
    per-stratum lookups and disagreement names would just miss. So the pin is verified
    here, and a mismatch is the same loud refusal as an unfinished arm.
    """
    manifest_sha = sha256_file(manifest_path)
    problems: list[str] = []
    for cid in config_ids:
        p = arm_paths(slice_dir, cid)
        if not p["decisions"].exists():
            problems.append(f"{cid}: no decisions.jsonl")
            continue
        if not p["journal"].exists():
            problems.append(
                f"{cid}: decisions.jsonl present but NO run-journal.json (still running?)"
            )
            continue
        journal = json.loads(p["journal"].read_text(encoding="utf-8"))
        scored_sha = str((journal.get("slice") or {}).get("manifest_sha256") or "")
        if not scored_sha:
            problems.append(
                f"{cid}: run-journal.json carries no slice.manifest_sha256 — the stream "
                "cannot be bound to a manifest, so its denominator cannot be trusted"
            )
        elif scored_sha != manifest_sha:
            problems.append(
                f"{cid}: scored against manifest {scored_sha[:16]}… but this readout loaded "
                f"{manifest_sha[:16]}… ({manifest_path}) — two populations, one denominator"
            )
    if problems:
        raise SliceIncomplete(
            "refusing to read out this slice — "
            + "; ".join(problems)
            + ". Wait for the runner to finish the arm (a readout over an in-flight stream "
            "measures a partial denominator and, for a verifier arm, un-demoted merges), or "
            "point --manifest at the manifest the arms were actually scored against."
        )


# --------------------------------------------------------------------------- primitives
def decided_action(
    rec: V.DecisionRecord, *, merge_threshold: float, reject_threshold: float
) -> str:
    """The record's DECIDED action: a confident merge/reject, or ``abstain``.

    One spelling for every readout below — the transition matrices, the disagreement count
    and the rates all key on this, so none of them can drift from MF-3.
    """
    return (
        V.confident_action(rec, merge_threshold=merge_threshold, reject_threshold=reject_threshold)
        or ABSTAIN
    )


def record_key(rec: V.DecisionRecord) -> str:
    """The join key across arms: the CONTENT key, falling back to the non-durable item_id."""
    return rec.pair_key or rec.item_id


def actions_by_key(
    records: list[V.DecisionRecord], *, merge_threshold: float, reject_threshold: float
) -> dict[str, str]:
    return {
        record_key(rec): decided_action(
            rec, merge_threshold=merge_threshold, reject_threshold=reject_threshold
        )
        for rec in records
    }


def _rate(num: float, den: float) -> float:
    return round(num / den, 6) if den else 0.0


# --------------------------------------------------------------------------- per arm
def stratum_counts(records: list[V.DecisionRecord]) -> dict[str, int]:
    out: dict[str, int] = {}
    for rec in records:
        out[rec.stratum or ""] = out.get(rec.stratum or "", 0) + 1
    return out


def summarize_arm(
    *,
    config: Any,
    records: list[V.DecisionRecord],
    n: int,
    manifest_strata: dict[str, int],
    reask_journal: list[dict[str, Any]],
    metrics: dict[str, Any] | None,
) -> dict[str, Any]:
    """Pooled + per-stratum label-free numbers for ONE arm, recomputed from the stream."""
    mt, rt = float(config.merge_threshold), float(config.reject_threshold)

    def block(recs: list[V.DecisionRecord], denom: int) -> dict[str, Any]:
        merges = rejects = 0
        floors: dict[str, int] = {}
        for rec in recs:
            act = decided_action(rec, merge_threshold=mt, reject_threshold=rt)
            if act == V.ACTION_MERGE:
                merges += 1
            elif act == V.ACTION_REJECT:
                rejects += 1
            if rec.override and V.is_merge_floor_label(rec.override):
                floors[rec.override] = floors.get(rec.override, 0) + 1
        confident = merges + rejects
        abstains = max(0, denom - confident)
        return {
            "n": denom,
            "scored": len(recs),
            "confident_merges": merges,
            "confident_rejects": rejects,
            "confident": confident,
            "abstains": abstains,
            "confident_merge_rate": _rate(merges, denom),
            "confident_reject_rate": _rate(rejects, denom),
            "abstain_rate": _rate(abstains, denom),
            "coverage": _rate(confident, denom),
            "floor_fires": dict(sorted(floors.items())),
            "floor_fire_rates": {k: _rate(v, denom) for k, v in sorted(floors.items())},
        }

    pooled = block(records, n)
    grouped: dict[str, list[V.DecisionRecord]] = {}
    for rec in records:
        grouped.setdefault(rec.stratum or "", []).append(rec)
    by_stratum: dict[str, Any] = {}
    for stratum, recs in sorted(grouped.items()):
        # The manifest header's count is the honest per-stratum denominator (review
        # advisory C): an item that produced no record is still an item a human must do.
        # A stratum the header does not know is a LOUD error, never a fallback to "records
        # seen" (review fix 3) — that fallback is precisely the chooseable denominator this
        # module exists to refuse, and it would fire for EVERY stratum if a header went
        # missing, quietly shrinking the MF-5 rates that gate certification.
        if stratum not in manifest_strata:
            raise ValueError(
                f"{config.id}: stratum {stratum!r} appears in the decision stream but not in "
                f"the manifest header's by_stratum {sorted(manifest_strata)} — the honest "
                "per-stratum denominator does not exist, and 'records seen' is not a "
                "substitute. Check that the manifest matches the arms that were scored."
            )
        by_stratum[stratum] = block(recs, int(manifest_strata[stratum]))

    new_floor_fires = sum(int(pooled["floor_fires"].get(f, 0)) for f in NEW_FLOORS)
    verifier = {
        "reasked": len(reask_journal),
        "confirmed": sum(1 for r in reask_journal if r.get("confirmed")),
        "demoted": sum(1 for r in reask_journal if r.get("demoted")),
        "demotions_in_stream": int(pooled["floor_fires"].get(M5_LABEL, 0)),
    }
    verifier["journal_vs_stream_mismatch"] = bool(
        reask_journal and verifier["demoted"] != verifier["demotions_in_stream"]
    )
    return {
        "config": config.id,
        "baseline": bool(config.baseline),
        "thresholds": {"merge": mt, "reject": rt},
        "n": n,
        "records": len(records),
        "pooled": pooled,
        "by_stratum": by_stratum,
        "new_floor_fires": new_floor_fires,
        "new_floor_fire_rate": _rate(new_floor_fires, n),
        "verifier": verifier,
        "cross_check": cross_check(pooled, metrics),
    }


def cross_check(pooled: dict[str, Any], metrics: dict[str, Any] | None) -> dict[str, Any]:
    """Our recompute vs the runner's own ``metrics.json``. A mismatch is LOUD, never silent."""
    if not metrics:
        return {
            "status": "MISSING",
            "note": "no metrics.json for this arm — nothing to cross-check against",
            "mismatches": [],
        }
    theirs = metrics.get("pooled") or {}
    mismatches = []
    for ours_key, theirs_key in (
        ("confident_merges", "confident_merges"),
        ("confident_rejects", "confident_rejects"),
        ("confident", "confident"),
        ("abstains", "abstains"),
        ("n", "n"),
    ):
        if theirs_key in theirs and pooled[ours_key] != theirs[theirs_key]:
            mismatches.append(
                {"field": ours_key, "readout": pooled[ours_key], "metrics_json": theirs[theirs_key]}
            )
    if "coverage" in theirs and round(float(theirs["coverage"]), 4) != round(
        float(pooled["coverage"]), 4
    ):
        mismatches.append(
            {
                "field": "coverage",
                "readout": round(float(pooled["coverage"]), 4),
                "metrics_json": round(float(theirs["coverage"]), 4),
            }
        )
    return {
        "status": "MISMATCH" if mismatches else "OK",
        "note": (
            "the runner's metrics.json disagrees with an independent recompute of the SAME "
            "frozen MF-3 formula — one of the two spellings is wrong; do not use either "
            "number until it is resolved"
        )
        if mismatches
        else "independent recompute agrees with the runner's metrics.json",
        "mismatches": mismatches,
    }


# --------------------------------------------------------------------------- comparisons
def transition_matrix(base: dict[str, str], other: dict[str, str]) -> dict[str, Any]:
    """baseline decided action x other arm's decided action, over the shared keys."""
    shared = sorted(set(base) & set(other))
    matrix = {a: dict.fromkeys(MATRIX_ACTIONS, 0) for a in MATRIX_ACTIONS}
    for key in shared:
        matrix[base[key]][other[key]] += 1
    changed = sum(matrix[a][b] for a in MATRIX_ACTIONS for b in MATRIX_ACTIONS if a != b)
    return {
        "pairs": len(shared),
        "only_in_baseline": len(set(base) - set(other)),
        "only_in_other": len(set(other) - set(base)),
        "matrix": matrix,
        "unchanged": sum(matrix[a][a] for a in MATRIX_ACTIONS),
        "changed": changed,
        "changed_rate": _rate(changed, len(shared)),
    }


def confident_disagreements(a: dict[str, str], b: dict[str, str]) -> dict[str, Any]:
    """Where BOTH arms are confident and they disagree (red flag (c)'s numerator)."""
    shared = sorted(set(a) & set(b))
    both = [k for k in shared if a[k] in CONFIDENT_ACTIONS and b[k] in CONFIDENT_ACTIONS]
    either = [k for k in shared if a[k] in CONFIDENT_ACTIONS or b[k] in CONFIDENT_ACTIONS]
    disagreeing = [k for k in both if a[k] != b[k]]
    return {
        "pairs": len(shared),
        "both_confident": len(both),
        "either_confident": len(either),
        "disagreements": len(disagreeing),
        "rate_of_both_confident": _rate(len(disagreeing), len(both)),
        "rate_of_either_confident": _rate(len(disagreeing), len(either)),
        "keys": disagreeing,
    }


def disagreement_rows(
    keys: list[str],
    *,
    manifest_by_key: dict[str, dict[str, Any]],
    winner: dict[str, str],
    runner_up: dict[str, str],
    winner_id: str,
    runner_up_id: str,
) -> list[dict[str, Any]]:
    """One row per confident disagreement, WITH NAMES — the diagnostic-sitting draw pool."""
    rows: list[dict[str, Any]] = []
    for key in keys:
        row = manifest_by_key.get(key) or {}
        left = row.get("left") or {}
        right = row.get("right") or {}
        rows.append(
            {
                "pair_key": key,
                "item_id": row.get("item_id", ""),
                "stratum": f"{row.get('producer', '')}:{row.get('decision_path') or 'None'}"
                if row
                else "",
                "producer": row.get("producer", ""),
                "decision_path": row.get("decision_path", ""),
                "left_name": left.get("canonical_name", ""),
                "right_name": right.get("canonical_name", ""),
                "left_entity_id": row.get("left_entity_id", ""),
                "right_entity_id": row.get("right_entity_id", ""),
                "combined_claims": row.get("combined_claims"),
                winner_id: winner.get(key, ""),
                runner_up_id: runner_up.get(key, ""),
            }
        )
    return rows


# --------------------------------------------------------------------------- red flags
def _flag(
    *,
    flag_id: str,
    rule: str,
    scope: str,
    value: float | None,
    bar: float | None,
    status: str,
    binding: bool,
    detail: str = "",
) -> dict[str, Any]:
    return {
        "id": flag_id,
        "rule": rule,
        "scope": scope,
        "value": value,
        "bar": bar,
        "status": status,
        "binding": binding,
        "detail": detail,
    }


def merge_rate_flags(
    *, arm: dict[str, Any], baseline: dict[str, Any], binding: bool
) -> list[dict[str, Any]]:
    """Red flag (a), pooled (always) + per stratum (MF-5 guard)."""
    flags: list[dict[str, Any]] = []
    base_rate = float(baseline["pooled"]["confident_merge_rate"])
    bar = round(base_rate * MERGE_RATE_MULTIPLIER, 6)
    value = float(arm["pooled"]["confident_merge_rate"])
    flags.append(
        _flag(
            flag_id="a-pooled",
            rule=RULE_MERGE_RATE,
            scope=f"{arm['config']} · pooled",
            value=value,
            bar=bar,
            status="FAIL" if value > bar else "PASS",
            binding=binding,
            detail=(
                f"baseline pooled confident-merge rate {base_rate:.6f} x "
                f"{MERGE_RATE_MULTIPLIER} = {bar:.6f}"
            ),
        )
    )
    for stratum, base_block in sorted(baseline["by_stratum"].items()):
        arm_block = arm["by_stratum"].get(stratum)
        base_conf = int(base_block["confident"])
        if arm_block is None:
            continue
        if base_conf < MIN_BASELINE_CONFIDENT_PER_STRATUM:
            flags.append(
                _flag(
                    flag_id=f"a-stratum:{stratum}",
                    rule=RULE_MERGE_RATE,
                    scope=f"{arm['config']} · stratum {stratum}",
                    value=float(arm_block["confident_merge_rate"]),
                    bar=round(float(base_block["confident_merge_rate"]) * MERGE_RATE_MULTIPLIER, 6),
                    status="NOT-EVALUATED",
                    binding=False,
                    detail=(
                        f"MF-5 small-stratum guard: baseline holds {base_conf} confident "
                        f"verdicts here (< {MIN_BASELINE_CONFIDENT_PER_STRATUM}); the rate is "
                        "reported, the flag is not evaluated"
                    ),
                )
            )
            continue
        s_bar = round(float(base_block["confident_merge_rate"]) * MERGE_RATE_MULTIPLIER, 6)
        s_val = float(arm_block["confident_merge_rate"])
        flags.append(
            _flag(
                flag_id=f"a-stratum:{stratum}",
                rule=RULE_MERGE_RATE,
                scope=f"{arm['config']} · stratum {stratum}",
                value=s_val,
                bar=s_bar,
                status="FAIL" if s_val > s_bar else "PASS",
                binding=binding,
                detail=f"baseline confident verdicts in stratum: {base_conf} (>= guard)",
            )
        )
    return flags


def floor_rate_flag(*, arm: dict[str, Any], binding: bool) -> dict[str, Any]:
    value = float(arm["new_floor_fire_rate"])
    return _flag(
        flag_id="b-new-floor-rate",
        rule=RULE_FLOOR_RATE,
        scope=f"{arm['config']} · pooled",
        value=value,
        bar=FLOOR_FIRE_BAR,
        status="FAIL" if value > FLOOR_FIRE_BAR else "PASS",
        binding=binding,
        detail=(
            f"{arm['new_floor_fires']} new-floor fires / {arm['n']} manifest rows "
            f"({', '.join(NEW_FLOORS)})"
        ),
    )


def disagreement_flag(disagree: dict[str, Any]) -> dict[str, Any]:
    value = float(disagree["rate_of_both_confident"])
    return _flag(
        flag_id="c-winner-vs-winner",
        rule=RULE_DISAGREEMENT,
        scope="winner vs runner-up",
        value=value,
        bar=DISAGREEMENT_BAR,
        status="FAIL" if value > DISAGREEMENT_BAR else "PASS",
        binding=True,
        detail=(
            f"{disagree['disagreements']} confident disagreements / "
            f"{disagree['both_confident']} both-confident pairs "
            f"(either-confident rate {disagree['rate_of_either_confident']})"
        ),
    )


def coverage_gate(winner: dict[str, Any]) -> dict[str, Any]:
    value = float(winner["pooled"]["coverage"])
    return {
        "rule": RULE_COVERAGE_GATE,
        "arm": winner["config"],
        "coverage": value,
        "bar": COVERAGE_BAR,
        "confident": winner["pooled"]["confident"],
        "n": winner["n"],
        "status": "PASS" if value >= COVERAGE_BAR else "FAIL",
        "on_fail": (
            "a coverage FAIL on the slice routes to the R5 precision-first fallback "
            "(D-IMPL-193 ruling 3), NOT to bar re-derivation"
        ),
    }


# --------------------------------------------------------- the owner's per-chunk metric
def per_chunk_metric(*, abstain_rate: float, arm_id: str) -> dict[str, Any]:
    """Human-intervention items per 100 ingested chunks — BOTH bases, gap reconciled.

    Two different quantities have both been called "per 100 chunks", and the review flagged
    the collision. They are labelled precisely here and never averaged:

    * **254 = a STOCK, dev-era.** ``47,627 open entity_merge items / 18,718 ingested
      chunks`` — the standing OPEN queue of this dev corpus (646 docs), i.e. items FILED
      per chunk and not yet closed, with the adjudication plane DARK. Dev-era testing
      artifacts (mixed pre- and post-redesign producers).
    * **279 = a FLOW, steady-state projection.** ``105.2 entity_merge items/doc / 37.7
      chunks/doc`` from the D-IMPL-193 Stage-B normalization — the post-redesign FILING
      rate per chunk, plane dark.
    * **The human load is a THIRD quantity, derived from either base**: filed-per-100 x the
      arm's abstain rate x (1 - residue reach). The residue factor is what makes it a human
      load rather than a queue size: 57.8% of the actual abstain population is caught by
      the Tier-5 keep-split residue and never reaches a person.
    """
    dev_base = OPEN_ENTITY_MERGE_ITEMS / INGESTED_CHUNKS * 100
    steady_base = STEADY_ITEMS_PER_DOC / STEADY_CHUNKS_PER_DOC * 100
    net = 1.0 - RESIDUE_REACH

    def derive(base: float) -> dict[str, float]:
        return {
            "filed_items_per_100_chunks": round(base, 2),
            "abstain_items_per_100_chunks_gross": round(base * abstain_rate, 2),
            "human_items_per_100_chunks_net_of_residue": round(base * abstain_rate * net, 2),
        }

    return {
        "arm": arm_id,
        "abstain_rate": round(abstain_rate, 6),
        "residue_reach": RESIDUE_REACH,
        "formula": (
            "human items per 100 ingested chunks = (filed items per 100 chunks) x "
            "(arm abstain rate) x (1 - residue reach 0.578)"
        ),
        "dev_era_measured": {
            "label": (
                "STOCK — standing OPEN entity_merge items per 100 ingested chunks, dev-era "
                "corpus, plane dark"
            ),
            "inputs": {
                "open_entity_merge_items": OPEN_ENTITY_MERGE_ITEMS,
                "ingested_chunks": INGESTED_CHUNKS,
                "ingested_docs": INGESTED_DOCS,
                "measured": "live counts, session 42 (timeout-bounded, index-backed)",
                "caveat": "dev-era testing artifacts; re-observe post-reset (D-IMPL-193 P5)",
            },
            **derive(dev_base),
        },
        "steady_state_projection": {
            "label": (
                "FLOW — entity_merge items FILED per 100 ingested chunks, Stage-B "
                "normalized post-redesign inflow, plane dark"
            ),
            "inputs": {
                "items_per_doc": STEADY_ITEMS_PER_DOC,
                "chunks_per_doc": STEADY_CHUNKS_PER_DOC,
                "source": "D-IMPL-193 ruling 2",
            },
            **derive(steady_base),
        },
        "definition_gap": (
            f"254 vs 279 is NOT a contradiction and NOT two estimates of one quantity: "
            f"{dev_base:.1f} is a STOCK (open items standing per 100 chunks across the "
            f"whole dev corpus, including pre-redesign producers and whatever the dev-era "
            f"campaigns already closed), {steady_base:.1f} is a FLOW (items filed per 100 "
            f"chunks measured on the 30-doc Stage-B slice under the post-redesign "
            f"producers). Both are PRE-plane; neither is a human load until multiplied by "
            f"the abstain rate and netted of the {RESIDUE_REACH:.3f} residue reach."
        ),
        "dimpl193_reproduction_check": {
            "note": (
                "D-IMPL-193 recorded 'rank-1 stack at c=0.7917 with residue ~25 per 100 "
                "chunks' — recomputed here with the same formula as an arithmetic check"
            ),
            "coverage": 0.7917,
            "human_items_per_100_chunks": round(steady_base * (1 - 0.7917) * net, 2),
        },
    }


# --------------------------------------------------------------------------- P5 check
def dev_coverage(loop_dir: Path, dev_arm: str) -> float | None:
    p = Path(loop_dir) / dev_arm / "scorecard.json"
    if not p.exists():
        return None
    data = json.loads(p.read_text(encoding="utf-8"))
    cov = (data.get("metrics") or {}).get("coverage")
    return float(cov) if cov is not None else None


def p5_check(arms: dict[str, dict[str, Any]], loop_dir: Path) -> dict[str, Any]:
    """Slice coverage vs dev coverage, per arm — direction and size (review §3)."""
    rows = []
    for arm_id, arm in arms.items():
        dev_arm = DEV_ARM_FOR.get(arm_id, arm_id)
        dev = dev_coverage(loop_dir, dev_arm)
        slice_cov = float(arm["pooled"]["coverage"])
        rows.append(
            {
                "arm": arm_id,
                "dev_candidate": dev_arm,
                "dev_coverage": dev,
                "slice_coverage": slice_cov,
                "delta": round(slice_cov - dev, 6) if dev is not None else None,
                "direction": (
                    "slice ABOVE dev"
                    if dev is not None and slice_cov > dev
                    else "slice BELOW dev"
                    if dev is not None
                    else "dev coverage unavailable"
                ),
            }
        )
    return {
        "hypothesis": (
            "P5: the boundary-oversampled dev gold UNDERSTATES production coverage, so the "
            "slice should read >= dev. The holdout number (0.6852) shows the gate can "
            "genuinely fail, so this is a named readout, not an expectation."
        ),
        "caveat": (
            "the denominators differ by construction — dev coverage is confident_scored / "
            "gold overlaps, slice coverage is the MF-3 label-free formula over manifest "
            "rows. The DIRECTION is the readout; the size is indicative."
        ),
        "rows": rows,
    }


# --------------------------------------------------------------------------- assembly
def build_readout(
    *,
    slice_dir: Path,
    configs_path: Path,
    manifest_path: Path,
    winner_id: str = WINNER_ID,
    runner_up_id: str = RUNNER_UP_ID,
    loop_dir: Path = DEFAULT_LOOP_DIR,
) -> dict[str, Any]:
    """Everything, from files only. Returns the ``readout.json`` payload."""
    meta, cands = load_configs(configs_path)
    header, rows = validate_manifest(manifest_path)
    n = len(rows)
    manifest_strata = {str(k): int(v) for k, v in (header.get("by_stratum") or {}).items()}
    manifest_by_key = {str(r.get("pair_key")): r for r in rows}

    by_id = {c.id: c for c in cands}
    baselines = [c.id for c in cands if c.baseline]
    if len(baselines) != 1:
        raise ValueError(
            f"expected exactly ONE arm with baseline = true in {configs_path}, got {baselines} "
            "— every delta and every red flag is measured against the baseline arm"
        )
    baseline_id = baselines[0]
    for role, cid in (("winner", winner_id), ("runner-up", runner_up_id)):
        if cid not in by_id:
            raise ValueError(
                f"{role} id {cid!r} is not declared in {configs_path}: {sorted(by_id)}"
            )

    assert_arms_complete(slice_dir, [c.id for c in cands], manifest_path=manifest_path)

    arms: dict[str, dict[str, Any]] = {}
    actions: dict[str, dict[str, str]] = {}
    for cand in cands:
        paths = arm_paths(slice_dir, cand.id)
        records = V.read_decisions(paths["decisions"])
        metrics = (
            json.loads(paths["metrics"].read_text(encoding="utf-8"))
            if paths["metrics"].exists()
            else None
        )
        arms[cand.id] = summarize_arm(
            config=cand,
            records=records,
            n=n,
            manifest_strata=manifest_strata,
            reask_journal=read_jsonl(paths["verifier"]),
            metrics=metrics,
        )
        actions[cand.id] = actions_by_key(
            records,
            merge_threshold=float(cand.merge_threshold),
            reject_threshold=float(cand.reject_threshold),
        )

    transitions = {
        "winner_vs_baseline": transition_matrix(actions[baseline_id], actions[winner_id]),
        "runner_up_vs_baseline": transition_matrix(actions[baseline_id], actions[runner_up_id]),
    }
    transitions["winner_vs_baseline"]["rows"] = baseline_id
    transitions["winner_vs_baseline"]["cols"] = winner_id
    transitions["runner_up_vs_baseline"]["rows"] = baseline_id
    transitions["runner_up_vs_baseline"]["cols"] = runner_up_id

    disagree = confident_disagreements(actions[winner_id], actions[runner_up_id])
    rows_out = disagreement_rows(
        disagree["keys"],
        manifest_by_key=manifest_by_key,
        winner=actions[winner_id],
        runner_up=actions[runner_up_id],
        winner_id=winner_id,
        runner_up_id=runner_up_id,
    )

    flags: list[dict[str, Any]] = []
    flags += merge_rate_flags(arm=arms[winner_id], baseline=arms[baseline_id], binding=True)
    flags += merge_rate_flags(arm=arms[runner_up_id], baseline=arms[baseline_id], binding=False)
    flags.append(floor_rate_flag(arm=arms[winner_id], binding=True))
    flags.append(floor_rate_flag(arm=arms[runner_up_id], binding=False))
    flags.append(disagreement_flag(disagree))

    gate = coverage_gate(arms[winner_id])
    binding_failures = [f["id"] for f in flags if f["binding"] and f["status"] == "FAIL"]
    advisory_failures = [f["id"] for f in flags if not f["binding"] and f["status"] == "FAIL"]
    mismatched = [a for a, v in arms.items() if v["cross_check"]["status"] == "MISMATCH"]

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "slice_dir": str(slice_dir),
        "inputs": {
            "configs": str(configs_path),
            "manifest": str(manifest_path),
            "manifest_items": n,
            "manifest_header": header,
            "meta": meta,
            "candidate_loop_dir": str(loop_dir),
        },
        "roles": {"baseline": baseline_id, "winner": winner_id, "runner_up": runner_up_id},
        "coverage_formula": COVERAGE_FORMULA,
        "arms": arms,
        "transitions": transitions,
        "winner_vs_runner_up": {k: v for k, v in disagree.items() if k != "keys"},
        "winner_vs_runner_up_keys": disagree["keys"],
        "disagreement_rows": rows_out,
        "red_flags": flags,
        "gate_rule_3": gate,
        "per_chunk_metric": per_chunk_metric(
            abstain_rate=float(arms[winner_id]["pooled"]["abstain_rate"]), arm_id=winner_id
        ),
        "p5_check": p5_check(arms, loop_dir),
        "verdict": {
            "binding_red_flag_failures": binding_failures,
            "advisory_red_flag_failures": advisory_failures,
            "coverage_gate": gate["status"],
            "metrics_json_mismatch_arms": mismatched,
            "blocks_certification": bool(binding_failures) or gate["status"] == "FAIL",
        },
    }


# --------------------------------------------------------------------------- rendering
def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:.2f}%"


def _matrix_table(t: dict[str, Any]) -> list[str]:
    out = [
        f"Rows = `{t['rows']}` (baseline) decided action · columns = `{t['cols']}` decided action. "
        f"{t['pairs']} shared pairs; changed {t['changed']} ({_pct(t['changed_rate'])}).",
        "",
    ]
    if t["only_in_baseline"] or t["only_in_other"]:
        # A partial join means the two arms did not decide the same population — visible in
        # the MARKDOWN, not only to a JSON reader (review fix 4).
        out += [
            f"> ‼ PARTIAL OVERLAP — {t['only_in_baseline']} pair(s) only in `{t['rows']}`, "
            f"{t['only_in_other']} only in `{t['cols']}`. The matrix counts the "
            f"{t['pairs']} shared pairs only; the arms did not decide the same population.",
            "",
        ]
    out += [
        "| baseline \\ arm | merge | reject | abstain | total |",
        "|---|---:|---:|---:|---:|",
    ]
    for a in MATRIX_ACTIONS:
        row = t["matrix"][a]
        out.append(
            f"| **{a}** | {row['merge']} | {row['reject']} | {row['abstain']} | "
            f"{sum(row.values())} |"
        )
    return out + [""]


def render_markdown(data: dict[str, Any]) -> str:
    roles = data["roles"]
    arms = data["arms"]
    L: list[str] = []
    L.append("# The 3k score-only slice — readout (session 42)")
    L.append("")
    L.append(
        f"Generated {data['generated_at']} from files only (no DB, no model, no clock in any "
        f"number). Slice `{data['slice_dir']}` · {data['inputs']['manifest_items']} manifest "
        f"rows · manifest `{data['inputs']['manifest']}`."
    )
    L.append("")
    L.append(
        f"Roles — baseline `{roles['baseline']}`, winner `{roles['winner']}`, runner-up "
        f"`{roles['runner_up']}` (NON-CERTIFIABLE comparison arm, plan §6 MF-6: its flags are "
        "reported ADVISORY and never set the exit code)."
    )
    L.append("")
    L.append(f"**Coverage formula (MF-3, frozen pre-numbers):** {data['coverage_formula']}")
    L.append("")

    verdict = data["verdict"]
    L.append("## Verdict")
    L.append("")
    L.append(
        f"- Gate rule 3 (winner coverage): **{verdict['coverage_gate']}**\n"
        f"- Binding red-flag failures: **{verdict['binding_red_flag_failures'] or 'none'}**\n"
        f"- Advisory (runner-up) red-flag failures: {verdict['advisory_red_flag_failures'] or 'none'}\n"
        f"- Blocks certification: **{verdict['blocks_certification']}**"
    )
    if verdict["metrics_json_mismatch_arms"]:
        L.append("")
        L.append(
            "> ‼ **METRICS MISMATCH** — the runner's `metrics.json` disagrees with this "
            f"independent recompute for: {verdict['metrics_json_mismatch_arms']}. One of the "
            "two spellings of the frozen formula is wrong; resolve before using either number."
        )
    L.append("")

    L.append("## 1. Per-arm, pooled")
    L.append("")
    L.append(
        "| arm | n | records | conf. merge | conf. reject | abstain | coverage | new-floor fires |"
    )
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    for arm_id, arm in arms.items():
        p = arm["pooled"]
        L.append(
            f"| `{arm_id}` | {arm['n']} | {arm['records']} | {p['confident_merges']} "
            f"({_pct(p['confident_merge_rate'])}) | {p['confident_rejects']} "
            f"({_pct(p['confident_reject_rate'])}) | {p['abstains']} ({_pct(p['abstain_rate'])}) | "
            f"{p['coverage']:.4f} | {arm['new_floor_fires']} "
            f"({_pct(arm['new_floor_fire_rate'])}) |"
        )
    L.append("")
    for arm_id, arm in arms.items():
        L.append(f"### `{arm_id}`")
        L.append("")
        L.append(
            f"Thresholds merge {arm['thresholds']['merge']} / reject "
            f"{arm['thresholds']['reject']} · metrics.json cross-check: "
            f"**{arm['cross_check']['status']}** — {arm['cross_check']['note']}"
        )
        if arm["cross_check"]["mismatches"]:
            L.append("")
            for m in arm["cross_check"]["mismatches"]:
                L.append(
                    f"- ‼ `{m['field']}`: readout {m['readout']} vs metrics.json "
                    f"{m['metrics_json']}"
                )
        L.append("")
        floors = arm["pooled"]["floor_fires"]
        if floors:
            L.append("Floor fires (rate over the manifest count):")
            L.append("")
            for label, k in floors.items():
                L.append(f"- `{label}`: {k} ({_pct(arm['pooled']['floor_fire_rates'][label])})")
            L.append("")
        v = arm["verifier"]
        if v["reasked"] or v["demotions_in_stream"]:
            L.append(
                f"Verifier: re-asked {v['reasked']}, confirmed {v['confirmed']}, demoted "
                f"{v['demoted']}; `{M5_LABEL}` in the stream {v['demotions_in_stream']}"
                + (" — ‼ JOURNAL/STREAM MISMATCH" if v["journal_vs_stream_mismatch"] else "")
            )
            L.append("")
        L.append("| stratum | n | conf. merge | conf. reject | abstain | coverage |")
        L.append("|---|---:|---:|---:|---:|---:|")
        for stratum, b in arm["by_stratum"].items():
            L.append(
                f"| `{stratum}` | {b['n']} | {b['confident_merges']} "
                f"({_pct(b['confident_merge_rate'])}) | {b['confident_rejects']} "
                f"({_pct(b['confident_reject_rate'])}) | {b['abstains']} | {b['coverage']:.4f} |"
            )
        L.append("")

    L.append("## 2. Verdict transition matrices")
    L.append("")
    L.append("### Winner vs baseline")
    L.append("")
    L += _matrix_table(data["transitions"]["winner_vs_baseline"])
    L.append("### Runner-up vs baseline")
    L.append("")
    L += _matrix_table(data["transitions"]["runner_up_vs_baseline"])
    d = data["winner_vs_runner_up"]
    L.append("### Winner vs runner-up — confident disagreements")
    L.append("")
    L.append(
        f"{d['disagreements']} confident disagreements over {d['both_confident']} pairs where "
        f"BOTH arms are confident = **{_pct(d['rate_of_both_confident'])}** "
        f"(over either-confident pairs: {_pct(d['rate_of_either_confident'])}). "
        f"Named pair list → `winner-vs-runnerup-disagreements.jsonl` (the diagnostic-sitting "
        "draw pool; DIAGNOSTIC gold, never a certification denominator)."
    )
    L.append("")

    L.append("## 3. Red flags (pre-declared; rule text beside every number)")
    L.append("")
    for f in data["red_flags"]:
        mark = {"PASS": "PASS", "FAIL": "FAIL", "NOT-EVALUATED": "n/e"}[f["status"]]
        L.append(
            f"- **[{mark}]** `{f['id']}` — {f['scope']} · value {f['value']} vs bar {f['bar']}"
            + ("" if f["binding"] else " · ADVISORY (non-certifiable arm)")
        )
        L.append(f"    - rule: {f['rule']}")
        if f["detail"]:
            L.append(f"    - {f['detail']}")
    L.append("")

    g = data["gate_rule_3"]
    L.append("## 4. Gate rule 3 (D-IMPL-193)")
    L.append("")
    L.append(
        f"**{g['status']}** — `{g['arm']}` coverage {g['coverage']:.4f} vs bar {g['bar']} "
        f"({g['confident']} confident / {g['n']} manifest rows)."
    )
    L.append("")
    L.append(f"> {g['rule']}")
    L.append("")
    L.append(f"On FAIL: {g['on_fail']}.")
    L.append("")

    pc = data["per_chunk_metric"]
    L.append("## 5. The owner's per-chunk metric")
    L.append("")
    L.append(f"Formula: {pc['formula']}. Winner abstain rate {_pct(pc['abstain_rate'])}.")
    L.append("")
    L.append(
        "| base | label | filed /100 chunks | abstain items /100 (gross) | HUMAN items /100 (net of residue) |"
    )
    L.append("|---|---|---:|---:|---:|")
    for key in ("dev_era_measured", "steady_state_projection"):
        b = pc[key]
        L.append(
            f"| `{key}` | {b['label']} | {b['filed_items_per_100_chunks']} | "
            f"{b['abstain_items_per_100_chunks_gross']} | "
            f"{b['human_items_per_100_chunks_net_of_residue']} |"
        )
    L.append("")
    L.append(
        "Inputs (cited, dev-era): "
        f"{OPEN_ENTITY_MERGE_ITEMS:,} open entity_merge items / {INGESTED_CHUNKS:,} ingested "
        f"chunks / {INGESTED_DOCS} docs, measured live this session — **dev-era corpus, "
        "testing artifacts; re-observe post-reset (D-IMPL-193 P5 caveat)**. Steady-state: "
        f"{STEADY_ITEMS_PER_DOC} items/doc ÷ {STEADY_CHUNKS_PER_DOC} chunks/doc, residue "
        f"reach {RESIDUE_REACH}."
    )
    L.append("")
    L.append(f"**Definition gap, reconciled:** {pc['definition_gap']}")
    L.append("")
    rc = pc["dimpl193_reproduction_check"]
    L.append(
        f"Arithmetic check — {rc['note']}: at coverage {rc['coverage']} this formula yields "
        f"{rc['human_items_per_100_chunks']} human items per 100 chunks."
    )
    L.append("")

    p5 = data["p5_check"]
    L.append("## 6. P5 hypothesis check — slice coverage vs dev coverage")
    L.append("")
    L.append(f"> {p5['hypothesis']}")
    L.append("")
    L.append("| arm | dev candidate | dev coverage | slice coverage | delta | direction |")
    L.append("|---|---|---:|---:|---:|---|")
    for r in p5["rows"]:
        dev = "—" if r["dev_coverage"] is None else f"{r['dev_coverage']:.4f}"
        delta = "—" if r["delta"] is None else f"{r['delta']:+.4f}"
        L.append(
            f"| `{r['arm']}` | `{r['dev_candidate']}` | {dev} | {r['slice_coverage']:.4f} | "
            f"{delta} | {r['direction']} |"
        )
    L.append("")
    L.append(f"Caveat: {p5['caveat']}")
    L.append("")
    return "\n".join(L) + "\n"


def write_outputs(data: dict[str, Any], slice_dir: Path) -> dict[str, Path]:
    slice_dir = Path(slice_dir)
    md = slice_dir / "readout.md"
    js = slice_dir / "readout.json"
    dis = slice_dir / "winner-vs-runnerup-disagreements.jsonl"
    md.write_text(render_markdown(data), encoding="utf-8")
    js.write_text(
        json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n",
        encoding="utf-8",
    )
    dis.write_text(
        "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
            for row in data["disagreement_rows"]
        ),
        encoding="utf-8",
    )
    return {"markdown": md, "json": js, "disagreements": dis}


# --------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--slice-dir", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--configs", type=Path, default=None, help="default: <slice-dir>/configs.toml")
    ap.add_argument(
        "--manifest", type=Path, default=None, help="default: <slice-dir>/manifest.jsonl"
    )
    ap.add_argument("--winner", default=WINNER_ID)
    ap.add_argument("--runner-up", dest="runner_up", default=RUNNER_UP_ID)
    ap.add_argument("--candidate-loop-dir", dest="loop_dir", type=Path, default=DEFAULT_LOOP_DIR)
    args = ap.parse_args(argv)

    slice_dir = Path(args.slice_dir)
    configs = args.configs or slice_dir / "configs.toml"
    manifest = args.manifest or slice_dir / "manifest.jsonl"
    try:
        data = build_readout(
            slice_dir=slice_dir,
            configs_path=configs,
            manifest_path=manifest,
            winner_id=args.winner,
            runner_up_id=args.runner_up,
            loop_dir=Path(args.loop_dir),
        )
    except (SliceIncomplete, ValueError, OSError, json.JSONDecodeError) as exc:
        # INPUT problems, all of them: an unfinished arm, a stream bound to another
        # manifest, a malformed config/manifest/decision line. Nothing was measured, so
        # this must not wear exit 1's "a binding red flag fired" meaning (review fix 5).
        print(f"! {type(exc).__name__}: {exc}")
        return 2
    except Exception:  # noqa: BLE001 - deliberate: a bug is not a measurement
        import traceback

        traceback.print_exc()
        print("!! CRASH — this is a bug in the readout tool, NOT a measurement result")
        return 10
    paths = write_outputs(data, slice_dir)
    print(render_markdown(data))
    print(f"wrote {paths['markdown']}, {paths['json']}, {paths['disagreements']}")
    v = data["verdict"]
    if v["blocks_certification"]:
        print(
            "!! BLOCKING — binding red flags "
            f"{v['binding_red_flag_failures'] or 'none'}; coverage gate {v['coverage_gate']}"
        )
    if v["metrics_json_mismatch_arms"]:
        # Checked AFTER the blocking print but returned FIRST: a mismatch says the numbers
        # themselves are unusable, which outranks what those numbers appear to say. Its own
        # code so an orchestrator cannot read it as either a clean run or a verdict.
        print(
            "!! METRICS MISMATCH — independent recompute disagrees with metrics.json for "
            f"{v['metrics_json_mismatch_arms']}; do not use either number until resolved"
        )
        return 3
    return 1 if v["blocks_certification"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
