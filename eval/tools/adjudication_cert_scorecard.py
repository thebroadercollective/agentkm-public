"""Certification scorecard — D-IMPL-193 rules 2/4/5 + rule 1 rev 2 (D-IMPL-195),
pure files, ONE attempt.

Which rules GATE, which pins are asserted, and every default path are constants on an
``Attempt`` row in ``ATTEMPTS``, selected by ``--attempt``:

  * ``cert-s43``          — attempt 1 (session 43): gates 1a/1b/2/4/5/canaries.
  * ``cert-s45-attempt2`` — attempt 2 (session 45, D-IMPL-197 (c)): gates 1a/1b/
    canaries/pins ONLY. Rule 2 is CARRIED (D-IMPL-197 (b)); rules 4/5 are computed as
    INFORMATION with a ``red_flag``; a pin/canary mismatch VOIDS rather than fails.

The rule ARITHMETIC (``score_rules``) is identical for every attempt — attempt 1's
scorecard stays byte-reproducible.

Inputs: the cert gold dir (manifest.jsonl with per-item `signal_class` journaled at
draw + verdicts.jsonl from the owner sitting) and the machine decision stream
(`adjudication_slice_run` output for the f7-stack config against the cert manifest).
Also re-asserts the canary requirement from the journaled loop streams (sha-pinned).

Conventions (§4.1): owner `unsure` + machine abstain = agreement; a confident machine
verdict on `unsure` is excluded from precision denominators. Claim-bearing =
combined_claims > 0. Machine abstain on a decided item is neither agreement nor an
error (tracked apart). Skipped items are excluded-and-journaled.

Every bar is printed beside its result. Exit 0 = scorecard written (whatever the
verdict); 2 = input problem.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

WILSON_Z = 1.96  # RS-2: rule 6's implemented instrument
CONFIDENT = {"merge", "reject"}
AGREE = {"accept": "merge", "reject": "reject"}

#: MF-2/MF-3: the prereg's pinned expectations — recorded BEFORE the draw. Any
#: mismatch at scorecard time = the substrate changed since pre-registration.
#: Module-level names are attempt 1's, kept because the unit tests monkeypatch them
#: and because attempt 1's scorecard must stay byte-reproducible; the live values are
#: read off the selected ``Attempt`` (see ``_attempt_pins``).
EXPECTED_CANARY_SHAS = {
    "canary-records.jsonl": "3c2be84463901747",
    "canary-records-firstpass.jsonl": "866317b59d628859",
}
EXPECTED_CANARY_SCORECARD = {
    "canary_false_merges": 0,
    "canary_flips": 0,
    "canary_status": "pass",
}
PREDICATE_FILE = Path("eval/tools/candidate_floors.py")
PREDICATE_SHA16 = "3a8940e72d840c83"

RULES_TEXT = [
    "1a: ZERO claim-bearing false merges on SIGNAL-class pairs (D-IMPL-195)",
    "1b: nonsignal claim-bearing FMs <= 1 @ n in [30,84], <= 2 @ n >= 85; n < 30 = attempt consumed (D-IMPL-195)",
    "1c: SEEDED here; certified complete only at Wilson(z=1.96) <= 5% @ >= 150 pooled nonsignal merges (D-IMPL-195)",
    "2 : reject precision >= 0.97 point estimate on >= 250 confident-reject overlaps; fewer = cannot pass (D-IMPL-193)",
    "3 : coverage >= 0.75 — MEASURED on the slice (0.8243, readout exit 0); not re-evaluated here (D-IMPL-193)",
    "4 : overall confident-verdict agreement >= 0.95 (D-IMPL-193)",
    "5 : stratum fails only at reject precision < 0.90 AND >= 3 false rejects (D-IMPL-193)",
    "6 : stage-2 reject Wilson <= 3% @ >= 500 pooled rejects — completes with the validation slice (D-IMPL-193)",
    "canaries: the f7-stack loop canary streams re-asserted green, sha-pinned (standing)",
]

RULES_TEXT_ATTEMPT2 = [
    "1a: GATING — ZERO claim-bearing false merges on SIGNAL-class pairs (D-IMPL-195)",
    "1b: GATING — nonsignal claim-bearing FMs <= 1 @ n in [30,84], <= 2 @ n >= 85; n < 30 = attempt consumed (D-IMPL-195)",
    "1c: SEEDED here for the f8-attempt2 config ONLY; cert-1's pool is NOT carried (different config) — complete at Wilson(z=1.96) <= 5% @ >= 150 pooled (D-IMPL-195)",
    "2 : CARRIED by D-IMPL-197 (b) — computed and reported on this gold, NOT gating (its overlap is < 250 by size)",
    "3 : re-asserted from existing evidence (f7-stack slice 0.8243; f8-attempt2 dev 0.7731) — not evaluated here (D-IMPL-197 (c))",
    "4 : INFORMATION — agreement computed on this gold; < 0.95 is a recorded RED FLAG, never a verdict term (D-IMPL-197 (c))",
    "5 : INFORMATION — failing strata computed on this gold; a failure is a recorded RED FLAG, never a verdict term (D-IMPL-197 (c))",
    "6 : stage-2 reject Wilson <= 3% @ >= 500 pooled rejects — completes with the validation slice (D-IMPL-193)",
    "canaries: GATING — the f8-attempt2 loop canary streams re-asserted green, sha-pinned (standing)",
    "pins: GATING — prompts, predicate, the scoring config row AND the machine run's own run-journal.json (manifest sha, thresholds, prompt sha, replicates, config row) re-asserted against the pre-registration; a missing journal or any mismatch VOIDS the attempt",
]


@dataclass(frozen=True)
class Attempt:
    """One pre-registered certification scoring contract. Constants, never CLI values."""

    campaign: str
    predicate_sha16: str
    canary_dir: Path
    canary_shas: dict[str, str]
    canary_scorecard: dict[str, object]
    gate_keys: tuple[str, ...]
    rules_text: list[str]
    gold: Path
    decisions: Path
    out: Path
    title: str
    verdict_pass: str
    #: sha256[:16] pins on the candidate's prompt files (attempt 2's ``pins`` block).
    prompt_shas: dict[str, str] = field(default_factory=dict)
    #: (config id, scoring configs.toml, candidates.toml) equivalence assertion.
    config_id: str = ""
    scoring_configs: Path | None = None
    candidates_toml: Path | None = None
    #: literal threshold pins asserted on the SCORING config row (independent of
    #: candidates.toml, so a drift in either file is caught).
    threshold_pins: dict[str, float] = field(default_factory=dict)
    #: MF-2: bind the MACHINE RUN, not files on disk. When true the scorer REQUIRES
    #: ``<decisions dir>/run-journal.json`` and asserts the run's own pins (manifest
    #: sha, thresholds, prompt sha, replicates, config row) against this attempt.
    require_run_journal: bool = False
    #: the replicate count the run must have used (``run-journal.json["replicates"]``).
    replicates_pin: int | None = None
    #: rule blocks computed but excluded from the verdict, with their recorded landing.
    carried: dict[str, str] = field(default_factory=dict)
    #: rule blocks reported as INFORMATION; a failure raises a red flag, not a FAIL.
    information: tuple[str, ...] = ()
    seed_note: str = ""
    #: attempt 2 (D-IMPL-197 (c)): a pin/canary mismatch means the substrate moved, so
    #: the attempt is VOID (re-pin and re-review), not FAILED.
    void_on_pin_mismatch: bool = False


#: Fields of a `[[config]]` row that change what the machine scores. Equality on these
#: is what the attempt-2 `pins` block asserts between the scoring configs.toml and the
#: candidates.toml row (`rationale`/`status` are prose and deliberately excluded).
SCORING_ACTIVE_FIELDS = (
    "verifier",
    "prompt_file",
    "hypernym_prompt_file",
    "payload_variant",
    "merge_floors",
    "merge_threshold",
    "reject_threshold",
    "lint_exempt_tokens",
    "lint_exemption_ruling",
)

ATTEMPTS: dict[str, Attempt] = {
    "cert-s43": Attempt(
        campaign="cert-s43",
        predicate_sha16=PREDICATE_SHA16,
        canary_dir=Path("eval/reports/session-41/candidate-loop/f7-stack"),
        canary_shas=EXPECTED_CANARY_SHAS,
        canary_scorecard=EXPECTED_CANARY_SCORECARD,
        gate_keys=("1a", "1b", "2", "4", "5", "canaries"),
        rules_text=RULES_TEXT,
        gold=Path("eval/reports/session-43/cert/gold"),
        decisions=Path("eval/reports/session-43/cert/machine/f7-stack/decisions.jsonl"),
        out=Path("eval/reports/session-43/cert/scorecard"),
        title="# Certification scorecard (session 43, ONE attempt)",
        verdict_pass="STAGE-1 CERTIFIED (pending 1c/rule-6 stage-2 completion)",
    ),
    "cert-s45-attempt2": Attempt(
        campaign="cert-s45-attempt2",
        predicate_sha16="7b5f10d1fca3493f",
        canary_dir=Path("eval/reports/session-41/candidate-loop/f8-attempt2"),
        canary_shas={
            "canary-records.jsonl": "80324757a5c79e31",
            "canary-records-firstpass.jsonl": "38ad3dfd81f47fb9",
        },
        canary_scorecard={
            "canary_false_merges": 0,
            "canary_flips": 0,
            "canary_status": "pass",
            "canary_missed_merges": 1,
            "canary_demoted_same": 4,
        },
        gate_keys=("1a", "1b", "canaries", "pins"),
        rules_text=RULES_TEXT_ATTEMPT2,
        gold=Path("eval/reports/session-45/cert-attempt-2/gold"),
        decisions=Path(
            "eval/reports/session-45/cert-attempt-2/machine/f8-attempt2/decisions.jsonl"
        ),
        out=Path("eval/reports/session-45/cert-attempt-2/scorecard"),
        title="# Certification scorecard — ATTEMPT 2 (session 45, rule 1 only, ONE attempt)",
        verdict_pass=(
            "STAGE-1 CERTIFIED for f8-attempt2 — rule 1 (attempt 2, D-IMPL-197 (c)); "
            "rule 2 carried by D-IMPL-197 (b); pending 1c/rule-6 stage-2 completion"
        ),
        prompt_shas={
            "eval/candidates/session-41/prompts/verifier-v2.md": "0a5ef93ba551dcc4",
            "eval/candidates/session-41/prompts/verifier-hypernym-v2.md": "1d310fa9d3764716",
        },
        config_id="f8-attempt2",
        threshold_pins={"merge_threshold": 0.90, "reject_threshold": 0.90},
        scoring_configs=Path("eval/reports/session-45/cert-attempt-2/configs.toml"),
        candidates_toml=Path("eval/candidates/session-41/candidates.toml"),
        carried={"2": "CARRIED by D-IMPL-197 (b) — not gating in attempt 2"},
        information=("4", "5"),
        require_run_journal=True,
        replicates_pin=2,
        seed_note=(
            "seeded for the f8-attempt2 config ONLY; cert-1's 60 nonsignal merges are "
            "f7-stack's stream and are NOT carried into this pool (different config)"
        ),
        void_on_pin_mismatch=True,
    ),
}

VOID_VERDICT = "VOID (pin mismatch — substrate changed since pre-registration)"

#: Attempt 1's pins keep their historical MODULE-level spelling (``EXPECTED_CANARY_SHAS``
#: / ``EXPECTED_CANARY_SCORECARD`` / ``PREDICATE_SHA16``) and the registry row defers to
#: those names at read time — attempt 1's scorecard must stay byte-reproducible and its
#: frozen unit tests monkeypatch exactly those globals. Later attempts read their own row.
LEGACY_PIN_ATTEMPT = "cert-s43"


def _attempt_pins(attempt: Attempt) -> tuple[dict[str, str], dict[str, object], str]:
    if attempt.campaign == LEGACY_PIN_ATTEMPT:
        return EXPECTED_CANARY_SHAS, EXPECTED_CANARY_SCORECARD, PREDICATE_SHA16
    return attempt.canary_shas, attempt.canary_scorecard, attempt.predicate_sha16


def sha16(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


def _toml_rows(path: Path, key: str) -> dict[str, dict]:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    return {r["id"]: r for r in (data.get(key) or []) if "id" in r}


def check_config_equivalence(attempt: Attempt) -> dict:
    """Pins: the scoring `[[config]]` row == the candidates.toml row, field by field."""
    detail: dict = {"config_id": attempt.config_id, "fields": {}, "passed": True}
    if not (attempt.scoring_configs and attempt.candidates_toml):
        return detail
    try:
        scoring = _toml_rows(attempt.scoring_configs, "config")
        canonical = _toml_rows(attempt.candidates_toml, "candidate")
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return {**detail, "passed": False, "error": f"{type(exc).__name__}: {exc}"}
    a, b = scoring.get(attempt.config_id), canonical.get(attempt.config_id)
    if a is None or b is None:
        return {
            **detail,
            "passed": False,
            "error": f"row {attempt.config_id!r} missing from "
            + (str(attempt.scoring_configs) if a is None else str(attempt.candidates_toml)),
        }
    for f in SCORING_ACTIVE_FIELDS:
        got, want = a.get(f), b.get(f)
        same = got == want
        detail["fields"][f] = {"scoring": got, "candidates": want, "match": same}
        if not same:
            detail["passed"] = False
    detail["thresholds"] = {}
    for f, want in attempt.threshold_pins.items():
        got = a.get(f)
        detail["thresholds"][f] = {"scoring": got, "pinned": want, "match": got == want}
        if got != want:
            detail["passed"] = False
    return detail


def check_static_pins(attempt: Attempt) -> dict:
    """The FILE half of the pins gate: prompt shas, predicate sha, config-row equivalence.

    Separately callable so it can be asserted against the working tree BEFORE the run
    exists (review S-2) — the run-journal half cannot pass until the machine has run.
    """
    detail: dict = {"prompts": {}}
    passed = True
    for rel, expected in attempt.prompt_shas.items():
        p = Path(rel)
        got = sha16(p) if p.exists() else None
        detail["prompts"][rel] = {"sha256_16": got, "expected": expected}
        if got != expected:
            passed = False
            detail["prompts"][rel]["MISMATCH"] = True
    detail["predicate_sha"] = sha16(PREDICATE_FILE) if PREDICATE_FILE.exists() else None
    detail["predicate_expected"] = attempt.predicate_sha16
    if detail["predicate_sha"] != attempt.predicate_sha16:
        passed = False
        detail["predicate_sha:MISMATCH"] = True
    cfg = check_config_equivalence(attempt)
    detail["config_row"] = cfg
    if not cfg["passed"]:
        passed = False
    return {"passed": passed, "detail": detail}


def _fail(detail: dict, why: str) -> dict:
    return {**detail, "passed": False, "error": why}


def check_run_journal(attempt: Attempt, decisions_dir: Path | None, gold_dir: Path | None) -> dict:
    """MF-2: bind the pins to the MACHINE RUN, via `adjudication_slice_run`'s journal.

    Hashing conventions are the RUNNER's, matched exactly (`adjudication_slice_run`):

    * ``slice.manifest_sha256`` — FULL 64-hex ``sha256_file(manifest)`` (runner:159-160,
      314, 574). Compared against ``sha256(gold/manifest.jsonl)`` in full hex.
    * ``prompt_file_sha256`` — FULL 64-hex sha of the arm's VERIFIER prompt file
      (``Runner.prompt_sha``, runner:339-349, 581). The attempt's ``prompt_shas`` pins
      are sha256[:16], so the journal value is truncated to 16 before comparison.
      The runner does NOT journal a top-level hypernym prompt sha (it enters only
      inside ``spec_sha``'s hash input, runner:364-367), so the hypernym prompt is
      bound by PATH here (config-row equivalence) and by CONTENT in the static pins.
    * ``thresholds`` — ``{"merge": …, "reject": …}`` (runner:579), i.e. the pin names
      ``merge_threshold``/``reject_threshold`` map onto ``merge``/``reject``.
    * ``replicates`` — the run's replicate count (runner:578).
    * ``config`` — ``asdict(Candidate)`` (runner:571); compared to the scoring
      ``configs.toml`` row on every ``SCORING_ACTIVE_FIELDS`` field.

    ``git_sha`` / ``km_toml_sha256`` / ``spec_sha256`` are RECORDED (S-4), not asserted.
    """
    detail: dict = {"checks": {}, "recorded": {}, "passed": True}
    if decisions_dir is None or gold_dir is None:
        return _fail(detail, "run-journal not checked: no decisions/gold directory supplied")
    path = decisions_dir / "run-journal.json"
    detail["path"] = str(path)
    if not path.exists():
        return _fail(detail, f"required run journal {path} is missing — the machine run is unbound")
    try:
        journal = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _fail(detail, f"{type(exc).__name__}: {exc}")
    if not isinstance(journal, dict):
        return _fail(detail, "run journal is not a JSON object")

    def record(name: str, got: object, want: object) -> None:
        ok = got == want
        detail["checks"][name] = {"journal": got, "pinned": want, "match": ok}
        if not ok:
            detail["passed"] = False

    manifest = gold_dir / "manifest.jsonl"
    want_manifest = hashlib.sha256(manifest.read_bytes()).hexdigest() if manifest.exists() else None
    slice_block = journal.get("slice") or {}
    record(
        "slice.manifest_sha256",
        slice_block.get("manifest_sha256") if isinstance(slice_block, dict) else None,
        want_manifest,
    )
    thresholds = journal.get("thresholds") or {}
    for pin_name, journal_key in (("merge_threshold", "merge"), ("reject_threshold", "reject")):
        if pin_name in attempt.threshold_pins:
            record(
                f"thresholds.{journal_key}",
                thresholds.get(journal_key) if isinstance(thresholds, dict) else None,
                attempt.threshold_pins[pin_name],
            )
    cfg = journal.get("config") or {}
    if not isinstance(cfg, dict):
        cfg = {}
    prompt_rel = cfg.get("prompt_file")
    want_prompt = attempt.prompt_shas.get(str(prompt_rel)) if prompt_rel else None
    got_prompt = journal.get("prompt_file_sha256")
    record(
        "prompt_file_sha256[:16]",
        got_prompt[:16] if isinstance(got_prompt, str) else None,
        want_prompt,
    )
    if want_prompt is None:
        detail["checks"]["prompt_file_sha256[:16]"]["note"] = (
            f"the run's prompt_file {prompt_rel!r} is not a pinned prompt for this attempt"
        )
    # The runner journals no top-level hypernym sha; assert it only if a future runner
    # starts writing one (belt-and-braces, never a silent skip).
    got_hyp = journal.get("hypernym_prompt_file_sha256")
    hyp_rel = cfg.get("hypernym_prompt_file")
    if got_hyp is not None:
        record(
            "hypernym_prompt_file_sha256[:16]",
            got_hyp[:16] if isinstance(got_hyp, str) else None,
            attempt.prompt_shas.get(str(hyp_rel)) if hyp_rel else None,
        )
    else:
        detail["recorded"]["hypernym_prompt_file_sha256"] = (
            "not journaled by the runner; bound by path (config row) + content (static pins)"
        )
    if attempt.replicates_pin is not None:
        record("replicates", journal.get("replicates"), attempt.replicates_pin)
    if attempt.scoring_configs and attempt.config_id:
        try:
            row = _toml_rows(attempt.scoring_configs, "config").get(attempt.config_id)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            row = None
            detail["checks"]["config.<scoring row>"] = {"error": f"{type(exc).__name__}: {exc}"}
            detail["passed"] = False
        if row is not None:
            for f in SCORING_ACTIVE_FIELDS:
                record(f"config.{f}", cfg.get(f), row.get(f))
        elif "config.<scoring row>" not in detail["checks"]:
            detail["checks"]["config.<scoring row>"] = {
                "error": f"row {attempt.config_id!r} missing from {attempt.scoring_configs}"
            }
            detail["passed"] = False
    for k in ("git_sha", "km_toml_sha256", "spec_sha256"):
        detail["recorded"][k] = journal.get(k)
    return detail


def check_pins(
    attempt: Attempt,
    decisions_dir: Path | None = None,
    gold_dir: Path | None = None,
) -> dict:
    """The attempt-2 `pins` gate: the static file pins AND the run-journal binding.

    Called with no directories it still reports the static half honestly, but an
    attempt that REQUIRES a run journal does not pass without one (MF-2).
    """
    static = check_static_pins(attempt)
    detail = dict(static["detail"])
    passed = static["passed"]
    if attempt.require_run_journal:
        rj = check_run_journal(attempt, decisions_dir, gold_dir)
        detail["run_journal"] = rj
        passed = passed and rj["passed"]
    return {"passed": passed, "detail": detail}


def override_census(machine: dict) -> dict[str, int]:
    """Recorded, never asserted: the `override` label census of the machine stream."""
    census: dict[str, int] = {}
    for r in machine.values():
        label = r.get("override") or ""
        census[label] = census.get(label, 0) + 1
    return dict(sorted(census.items()))


def wilson_upper(k: int, n: int, z: float = WILSON_Z) -> float:
    p = k / n
    d = 1 + z * z / n
    return (p + z * z / (2 * n) + z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / d


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


class RawActionInvariantError(ValueError):
    """S-4: a confident machine record carried replicate_flip/override.

    The raw-action-as-confident-action equivalence rests on the invariant that
    `decide()` never persists a flipped/overridden confident verdict. Raised, not
    printed, so callers choose their own reporting.
    """

    def __init__(self, pair_key: str) -> None:
        super().__init__(pair_key)
        self.pair_key = pair_key


def score_rules(items: dict, verdicts: dict, machine: dict) -> tuple[dict[str, dict], list[dict]]:
    """Pure rule arithmetic: §4.1 overlap accounting + rules 1a/1b/1c/2/4/5.

    `items` is item_id -> gold manifest row (each carrying `pair_key`, draw-time
    `signal_class`, `stratum`, `combined_claims`, `left`/`right`); `verdicts` is
    item_id -> owner verdict; `machine` is pair_key -> decision record. Every item
    must have a verdict and a machine decision (main() enforces that upstream).

    Returns `(results, false_merge_rows)`. `results` carries the rule blocks
    (`1a`, `1b`, `1c_seed`, `2`, `4`, `5`) plus a `_overlap` block of reporting-only
    counters (`abstain_on_decided`, `unsure_excluded`, `unsure_agree`) that the
    scorecard reports OUTSIDE its results block — pop it before serializing.
    Asserts no pins, prints nothing, touches no files.
    """
    # ---- overlap accounting (§4.1) --------------------------------------
    conf_scored = agree = 0
    abstain_on_decided = unsure_excluded = unsure_agree = 0
    fm_signal = fm_nonsignal = 0
    fm_rows: list[dict] = []
    fr_by_stratum: dict[str, list[int]] = {}  # stratum -> [confident_rejects, false_rejects]
    conf_rejects = reject_agree = 0
    nonsignal_merges = 0
    for it in items.values():
        m = machine[it["pair_key"]]
        action, owner = m["action"], verdicts[it["item_id"]]
        if action == "merge" and it["signal_class"] == "nonsignal" and owner != "unsure":
            nonsignal_merges += 1
        if owner == "unsure":
            if action in CONFIDENT:
                unsure_excluded += 1
            else:
                unsure_agree += 1
            continue
        if action not in CONFIDENT:
            abstain_on_decided += 1
            continue
        conf_scored += 1
        # S-4: the raw-action-as-confident-action equivalence rests on this invariant
        # (decide() never persists a flipped/overridden confident verdict).
        if m.get("replicate_flip") or m.get("override"):
            raise RawActionInvariantError(it["pair_key"])
        if action == "reject":
            conf_rejects += 1
            st = fr_by_stratum.setdefault(it.get("stratum") or "", [0, 0])
            st[0] += 1
            if owner == "accept":
                st[1] += 1
            else:
                reject_agree += 1
        if action == AGREE[owner]:
            agree += 1
        elif action == "merge":
            row = {
                "pair_key": it["pair_key"],
                "left": it["left"]["canonical_name"],
                "right": it["right"]["canonical_name"],
                "signal_class": it["signal_class"],
                "claim_bearing": int(it.get("combined_claims") or 0) > 0,
            }
            fm_rows.append(row)
            if row["claim_bearing"]:
                if it["signal_class"] == "signal":
                    fm_signal += 1
                else:
                    fm_nonsignal += 1

    # ---- the rules ------------------------------------------------------
    results: dict[str, dict] = {}
    results["1a"] = {"claim_bearing_signal_fms": fm_signal, "passed": fm_signal == 0}
    n_ns = nonsignal_merges
    if n_ns < 30:
        r1b = {"n_nonsignal_merges": n_ns, "passed": False, "landing": "ATTEMPT CONSUMED (n<30)"}
    else:
        bound = 1 if n_ns <= 84 else 2
        r1b = {
            "n_nonsignal_merges": n_ns,
            "bound": bound,
            "claim_bearing_nonsignal_fms": fm_nonsignal,
            "passed": fm_nonsignal <= bound,
        }
    results["1b"] = r1b
    results["1c_seed"] = {
        "pooled_nonsignal_merges": n_ns,
        "pooled_fms": fm_nonsignal,
        "wilson_upper_at_pool": round(wilson_upper(fm_nonsignal, n_ns), 4) if n_ns else None,
        "note": "seeded; certifies complete only at >=150 pooled (D-IMPL-195 1c)",
    }
    rp = (reject_agree / conf_rejects) if conf_rejects else None
    results["2"] = {
        "confident_reject_overlaps": conf_rejects,
        "reject_precision": round(rp, 4) if rp is not None else None,
        "passed": conf_rejects >= 250 and rp is not None and rp >= 0.97,
        "landing": None
        if conf_rejects >= 250
        else "CANNOT PASS (overlaps < 250), attempt consumed",
    }
    # Rule 4's denominator matches the RATIFIED convention exactly
    # (adjudication_calibrate._confident_scored): confident machine verdicts on
    # non-unsure gold ONLY — abstains-on-decided and unsure-agreements are
    # reported apart, never in this rate.
    oa = agree / conf_scored if conf_scored else None
    results["4"] = {
        "agreement": round(oa, 4) if oa is not None else None,
        "n": conf_scored,
        "passed": oa is not None and oa >= 0.95,
    }
    stratum_fails = {
        s: {"confident_rejects": n, "false_rejects": fr, "precision": round(1 - fr / n, 4)}
        for s, (n, fr) in fr_by_stratum.items()
        if n and fr >= 3 and (1 - fr / n) < 0.90
    }
    results["5"] = {"failing_strata": stratum_fails, "passed": not stratum_fails}
    results["_overlap"] = {
        "abstain_on_decided": abstain_on_decided,
        "unsure_excluded": unsure_excluded,
        "unsure_agree": unsure_agree,
    }
    return results, fm_rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--attempt", default="cert-s43", choices=sorted(ATTEMPTS))
    ap.add_argument("--gold", type=Path, default=None)
    ap.add_argument("--decisions", type=Path, default=None)
    ap.add_argument("--canary-dir", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    attempt = ATTEMPTS[args.attempt]
    expected_canary_shas, expected_canary_card, predicate_sha16 = _attempt_pins(attempt)
    if args.gold is None:
        args.gold = attempt.gold
    if args.decisions is None:
        args.decisions = attempt.decisions
    if args.canary_dir is None:
        args.canary_dir = attempt.canary_dir
    if args.out is None:
        args.out = attempt.out

    lines = load_jsonl(args.gold / "manifest.jsonl")
    if not lines or not lines[0].get("_header"):
        print("input problem: gold manifest missing/headerless", file=sys.stderr)
        return 2
    items = {r["item_id"]: r for r in lines[1:]}
    if any("signal_class" not in r for r in items.values()):
        print("input problem: manifest rows lack draw-time signal_class labels", file=sys.stderr)
        return 2
    verdicts = {v["item_id"]: v["verdict"] for v in load_jsonl(args.gold / "verdicts.jsonl")}
    skipped = sorted(i for i in items if i not in verdicts)
    for i in skipped:
        del items[i]
    machine = {r["pair_key"]: r for r in load_jsonl(args.decisions)}
    missing = [it["pair_key"] for it in items.values() if it["pair_key"] not in machine]
    if missing:
        print(f"input problem: {len(missing)} gold pairs lack machine decisions", file=sys.stderr)
        return 2

    try:
        results, fm_rows = score_rules(items, verdicts, machine)
    except RawActionInvariantError as exc:
        print(
            f"input problem: confident record {exc.pair_key[:12]} carries "
            "replicate_flip/override — the raw-action convention is violated",
            file=sys.stderr,
        )
        return 2
    # reporting-only overlap accounting; never part of the serialized results block
    overlap = results.pop("_overlap")
    abstain_on_decided = overlap["abstain_on_decided"]
    unsure_excluded = overlap["unsure_excluded"]
    unsure_agree = overlap["unsure_agree"]

    # ---- canary re-assert (MF-2: compared against the prereg's PINNED values) ----
    canary_ok, canary_detail = True, {}
    for fname, expected_sha in expected_canary_shas.items():
        p = args.canary_dir / fname
        if not p.exists():
            print(f"input problem: canary stream {p} missing", file=sys.stderr)
            return 2
        got = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
        canary_detail[fname] = got
        if got != expected_sha:
            canary_ok = False
            canary_detail[f"{fname}:MISMATCH"] = f"expected {expected_sha}"
    m6 = m7 = 0
    for r in load_jsonl(args.canary_dir / "canary-records.jsonl"):
        if r.get("override") == "M6_single_token_containment":
            m6 += 1
        if r.get("override") == "M7_hypernym_nonconfirm":
            m7 += 1
    canary_detail["m6_fires"] = m6
    canary_detail["m7_fires"] = m7
    if m6 > 3:
        canary_ok = False
    loop_card = json.loads((args.canary_dir / "scorecard.json").read_text(encoding="utf-8"))
    loop_metrics = loop_card.get("metrics", loop_card)
    for k, expected in expected_canary_card.items():
        got = loop_metrics.get(k)
        canary_detail[k] = got
        if got != expected:
            canary_ok = False
            canary_detail[f"{k}:MISMATCH"] = f"expected {expected}"
    canary_detail["predicate_sha"] = hashlib.sha256(PREDICATE_FILE.read_bytes()).hexdigest()[:16]
    if canary_detail["predicate_sha"] != predicate_sha16:
        canary_ok = False
        canary_detail["predicate_sha:MISMATCH"] = f"expected {predicate_sha16} (MF-3)"
    results["canaries"] = {"passed": canary_ok, "detail": canary_detail}

    # ---- pins block (attempt 2): prompts + predicate + the scoring config row ----
    if "pins" in attempt.gate_keys:
        results["pins"] = check_pins(attempt, args.decisions.parent, args.gold)
    # ---- carried / information rules: computed, reported, NEVER in the verdict ----
    red_flags: list[str] = []
    for key, landing in attempt.carried.items():
        if key in results:
            results[key]["landing"] = landing
    for key in attempt.information:
        block = results.get(key)
        if block is None:
            continue
        block["red_flag"] = not block["passed"]
        if block["red_flag"]:
            red_flags.append(key)
    if attempt.seed_note:
        results["1c_seed"]["note"] = attempt.seed_note + " — " + results["1c_seed"]["note"]

    # ---- verdict + RS-1 target check ------------------------------------
    gate_keys = attempt.gate_keys
    passed = all(results[k]["passed"] for k in gate_keys)
    pins_ok = results.get("pins", {"passed": True})["passed"]
    voided = attempt.void_on_pin_mismatch and not (pins_ok and canary_ok)
    n_ns = results["1c_seed"]["pooled_nonsignal_merges"]
    fm_nonsignal = results["1c_seed"]["pooled_fms"]
    point = (fm_nonsignal / n_ns) if n_ns else None
    # RS-1: a TARGET, never a bar. Only the too-high side can trigger at cert n —
    # 0 observed is statistically indistinguishable from 1% at n~52 (no trigger).
    rs1 = {
        "target": 0.01,
        "observed_point_rate": round(point, 4) if point is not None else None,
        "investigation_triggered": point is not None and point > 0.03,
        "note": "RS-1: a TARGET, never a bar; observed > ~3% -> recorded investigation (owner wording, D-IMPL-195)",
    }
    out = {
        "rules_text": attempt.rules_text,
        "results": results,
        "verdict": VOID_VERDICT if voided else (attempt.verdict_pass if passed else "FAIL"),
        "false_merge_rows": fm_rows,
        "rs1_target_check": rs1,
        "skipped_items": {"count": len(skipped), "item_ids": skipped},
        "abstain_on_decided": abstain_on_decided,
        "unsure": {"excluded_confident": unsure_excluded, "agree_abstain": unsure_agree},
        "honesty": [
            "1b's discrimination is model-derived (Poisson), not measured (D-IMPL-195 §1)",
            "1a's zero is zero-OBSERVED pre-cert (Wilson upper ~11-20% at the judged n)",
        ],
    }
    if attempt.information:
        out["red_flags"] = red_flags
    if attempt.config_id:
        journal_path = args.decisions.parent / "run-journal.json"
        run_journal: dict = {}
        if journal_path.exists():
            loaded = json.loads(journal_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                run_journal = loaded
        # Recorded, never asserted (prereg Pins row: M8/M9 enter through src, not the
        # config row — the census is how their firing is visible after the fact).
        # S-4: the run's git sha and km.toml sha go on the record beside the spec sha.
        out["provenance"] = {
            "attempt": attempt.campaign,
            "config_id": attempt.config_id,
            "override_census": override_census(machine),
            "run_journal_spec_sha256": run_journal.get("spec_sha256"),
            "run_journal_git_sha": run_journal.get("git_sha"),
            "run_journal_km_toml_sha256": run_journal.get("km_toml_sha256"),
        }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    md = [attempt.title, ""]
    md += [f"**VERDICT: {out['verdict']}**", ""]
    for k in gate_keys:
        md.append(
            f"- [{'PASS' if results[k]['passed'] else 'FAIL'}] {k}: {json.dumps(results[k], ensure_ascii=False)[:300]}"
        )
    md += ["", "```json", json.dumps(out, ensure_ascii=False, indent=2), "```"]
    args.out.with_suffix(".md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(out["verdict"])
    for k in gate_keys:
        print(f"  {k}: {'PASS' if results[k]['passed'] else 'FAIL'}")
    print(f"wrote {args.out.with_suffix('.json')} + .md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
