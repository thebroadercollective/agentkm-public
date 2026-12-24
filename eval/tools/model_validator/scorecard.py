"""E6 validator — the scorecard and the bars/overlay freeze (Task 10, design §1.5 + §2.6).

This is the module that turns a run directory into the ONE artefact the owner reads: benefits
(Tier 1 deltas) against regressions (Tier 2/3 deltas), every number carrying its trust label,
and a SWAP / SWAP-WITH-CONDITIONS / SWAP-PENDING-W2 / SWAP-PENDING-OWNER / NO-SWAP /
WITHHELD recommendation.
**The validator never flips anything** (design §2.6): the recommendation is an input to the
owner's decision, not a decision.

Nothing here does arithmetic on a number it did not also police. Three mechanisms, in order:

1. **The freeze (`[M10]`, D-IMPL-191), anchored in GIT.** `bars.toml` is pinned at the
   pre-execution review and its sha256 is written into the first candidate's arm record. `build`
   refuses (exit 4) when the file on disk hashes differently, when the alias overlay has moved
   (`[F5]`), or when `[meta].baseline_run` is not the incumbent directory actually being read.

   The sha alone was not a freeze (Fable review, session 68, blocker B1): the record it is
   compared against lives in `arms.json`, and `arms.json` lives in the run root, so editing a bar
   post-pin cost nothing — a NEW run root, the incumbent directory copied in, both arms
   re-registered, and the edited file's sha is simply what the new record says. Four further
   refusals close it, all in `bars.check_git_freeze` and the canonical-path checks:

   * the pin commit carries an **annotated tag** `e6-pin-<window>`, and no commit since it may
     have touched `bars.toml` or the overlay;
   * neither file may be dirty in the working tree;
   * both must be read from their **canonical repo paths** — `--bars /elsewhere` was never
     compared to the record's `bars_path`, which made the flag a bar-softening tool;
   * `[meta].pinned_commit` is the pin commit's **PARENT** (so the field can exist before the
     commit does, instead of being decorative and circular) and must be an ancestor of every
     candidate arm record's `commit`.

   A bar cannot be softened at the sitting: softening it changes the sha, and un-softening the
   history takes a commit that `git log <tag>..HEAD` prints.
2. **The stamp rules (`[F3][F4]`).** Every `scored.json` carries the arm, the shas and a
   `scored_utc` (`arms.stamp`). Candidate files must post-date the candidate's registration and
   carry the pinned shas; **incumbent files must pre-date `pinned_utc`** — that is the real
   freeze on the baseline, because a baseline re-scored after the bars were set could have been
   chosen to fit them. The ONE exemption is the incumbent's `scope/scored.json`, which is
   deliberately re-scored after the pin under the pinned overlay (F4): it is accepted when its
   `raw_sha256` matches **`[meta].baseline_scope_raw_sha256`, recorded at the pin** (`[M1]`), and
   that log's header `started_utc` pre-dates the pin `[G3]` — i.e. when the MODEL TIME is
   provably pre-pin even though the arithmetic is not. Comparing the scored file only to
   whatever `raw.jsonl` sits in the directory today was circular: `scope --resume` after the pin
   appends new model time to that log, re-scores, and the exemption still holds because both
   sides moved together.
3. **Fail-safe on absence.** A bound the run does not carry is `unmeasured`, and an unmeasured
   bound WITHHOLDS the verdict. A missing file never reads as a pass (invariant 5: measured,
   not assumed).

WITHHELD versus exit 4, since the two are easy to confuse: **exit 4 means the evidence is not
admissible** (a moved bar, a mis-stamped file) and there is nothing to talk about; **WITHHELD
means the evidence is admissible but incomplete** (bars not pinned yet, a leg missing, a
non-evidential probe) — the tables still render, with the reason in place of the verdict.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from model_validator import REPO_ROOT
from model_validator import arms as arms_mod
from model_validator import bars as bars_mod
from model_validator.arms import INCUMBENT, ArmMissing, ArmRecord, load_arm
from model_validator.common import (
    DEFAULT_WINDOW,
    TRUST_OCR,
    TRUST_REAL,
    TRUST_SCOPE,
    TRUST_W2,
    W2_RETRIEVAL,
    WINDOWS,
    RunPaths,
    sha256_file,
    utc_now,
    write_json,
)

__all__ = [
    "BenefitRow",
    "RegressionRow",
    "Scorecard",
    "ScorecardRefused",
    "build",
    "evaluate_bound",
    "render_markdown",
]

#: Exit code for an INADMISSIBLE reading (a moved bar/overlay, a mis-stamped file). Distinct
#: from 2 (operator error: a path that does not exist) and from 0 (a rendered scorecard, even a
#: WITHHELD one — WITHHELD is a result, not a failure).
EXIT_REFUSED = 4

TRUST_POLARITY = "Fable-silver pack (polarity)"

#: The window the claim-plane task leg lives in `[B2][F8]`. One spelling, in `common` `[B1]`.
W2_WINDOW = W2_RETRIEVAL

#: Verdict strings, in the order of decreasing goodness. Also the vocabulary PREREG §6 uses.
SWAP = "SWAP"
SWAP_WITH_CONDITIONS = "SWAP-WITH-CONDITIONS"
SWAP_PENDING_W2 = "SWAP-PENDING-W2"
#: PREREG-e6-w2 §7: window 2's verdict CEILING while `[verdict].open7_ruling` is empty. A
#: generation swap breaks D-IMPL-243 #1's ONE weights identity (`km-generate` would be the
#: candidate while `[extraction].endpoint` stays the incumbent), which is an owner decision and
#: not a defect any scorecard can rule on. A CEILING only ever lowers: NO-SWAP and WITHHELD
#: stand unchanged, and only SWAP / SWAP-WITH-CONDITIONS are rendered as this instead.
SWAP_PENDING_OWNER = "SWAP-PENDING-OWNER"
NO_SWAP = "NO-SWAP"
WITHHELD = "WITHHELD"
#: OI-418 / owner ruling S88-R4 (session 88): the verdict word for a window whose GATED SET IS
#: EMPTY. `bars.gated_bars()` returning `[]` means no bound exists whose breach or clearance a
#: swap recommendation could rest on — every remaining row is report-only, inert or foreign —
#: so the ruling is the OWNER'S (window 2's act 15), taken on the paired report-only readings,
#: and the scorecard says so instead of falling through to a vacuous SWAP. It is a SEVENTH
#: word, deliberately carrying no `SWAP` substring: a record quoting it must never read as a
#: swap recommendation. WITHHELD still precedes it — see `_verdict`.
DEFERRED_TO_OWNER = "DEFERRED-TO-OWNER"

#: The `[verdict]` key carrying §7's ruling. PRESENT-AND-EMPTY is the pre-registered "unruled"
#: state; ABSENT means the window never had a §7 decision to take (w1/w1b), so the ceiling does
#: not apply there at all. The two are deliberately different `[Y8]`.
OPEN7_RULING_KEY = "open7_ruling"

#: PREREG-e6-w2 §7's ruling, RULED — owner ruling R5, 2026-09-14, session 87
#: (`eval/reports/session-87/owner-rulings.md`). The window-2 verdict ceiling is NO LONGER
#: `SWAP-PENDING-OWNER`: a SWAP verdict is reachable. What a swap COMMISSIONS is this, and it
#: is printed on every swap verdict this window renders, because a recommendation whose
#: consequence is written down somewhere else is a recommendation the reader acts on without
#: it. D-IMPL-243 #1 (ONE weights identity) is amended by citation: the identity is preserved
#: for the CLAIM PLANE by option 3, not by refusing the generate swap.
OPEN7_SWAP_CONSEQUENCE = (
    "SWAP CONSEQUENCE (PREREG-e6-w2 §7, owner ruling R5, session 87): a swap commissions the "
    "option-3 build — the 27B in a synthesis-path role for /ask composition while the claim "
    "plane keeps the incumbent weights in BOTH phases (a separate alias / dispatcher engine / "
    "routing change, a Wave 8 scope addition); option 2 (accepted divergence) only if option 3 "
    "proves infeasible. The 27B MUST NOT be applied to the claim plane on the strength of this "
    "verdict. The validator applies nothing (design §2.6) and has no --apply path — it cannot "
    "flip an endpoint, and `test_the_validator_has_no_apply_path_to_refuse` is what keeps that "
    "true; the day one is built it refuses without an explicit --synthesis-only-role-built "
    "attestation"
)

#: Scope ratings (design §1.5 / §1.4). HIGH means "worth a full validator run", never "swap".
HIGH, MODERATE, NONE = "HIGH", "MODERATE", "NONE"

#: gfail headline, most-preferred first, and the scorecard RECORDS which one it used — a
#: scorecard that silently changed which rate it compared would be the worst possible kind of
#: quiet. `M11`: `not_in_canon_rate` was in this list and no scorer has ever emitted it (the
#: name it referred to became `fabricated_rate`), so it was a dead fallback that could only
#: ever have fired on a hand-written file.
GFAIL_HEADLINE_KEYS = (
    "fabricated_rate",
    "unlocated_failure_rate",
    "grounding_failure_rate",
)

#: Floating-point slack at the bound `[minor 1]`. A candidate that lands EXACTLY on its bar
#: must pass it; without this, `0.1 + 0.2 - 0.3 > 0` turns a pre-registered equality into a
#: breach, and the operator has no way to tell that from a real one.
EPS = 1e-12

#: Fallback suite headline metrics, most-preferred first (`km.evalx.scoring`): extraction f1
#: (extraction.py:196), resolution false_merge_rate (resolution.py:54 — LOWER is better, the
#: `false_merge_max` gate's metric, km.toml:1446), contradiction per_type_accuracy with the
#: pooled accuracy as the fallback the suite itself falls back to (contradiction.py:134-145).
#:
#: These are DEFAULTS ONLY `[M5]`. Which key a bound is compared on is itself a pre-registered
#: bar, and a bar that lives in a module constant is not covered by the bars sha — swapping
#: `per_type_accuracy` for `accuracy` here would have moved a pinned bound without moving its
#: sha. Every `[tier2]` row now names its own `metric`, and these apply only where a row does
#: not (which, for the shipped file, is nowhere).
SUITE_METRICS: dict[str, tuple[str, ...]] = {
    "extraction": ("f1",),
    "resolution": ("false_merge_rate",),
    "contradiction": ("per_type_accuracy", "accuracy"),
}

#: Keys whose presence on a tier-2 leg file means the reading is NOT EVIDENCE, with the reason
#: `[L5-fix §4]`. A suite is void on any of them; the value each must NOT hold is the second
#: element. Applied uniformly rather than per call site so a new leg cannot forget one.
SUITE_VOID_RULES: tuple[tuple[str, Any, str], ...] = (
    ("voided", True, "engine identity or placement moved between the before/after reads"),
    ("timed_out", True, "the suite timed out — a partial suite is not a suite"),
    ("fence_present", False, "no identity fence (only --allow-unfenced dry runs produce this)"),
    ("report_is_for_suite", False, "the persisted report does not name this suite"),
)


class ScorecardRefused(RuntimeError):
    """The reading is not admissible — exit 4. The message names both sides of the mismatch."""


# --------------------------------------------------------------------------- small readers


def _read_json(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ScorecardRefused(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(body, dict):
        raise ScorecardRefused(f"{path} is not a JSON object")
    return body


def _utc(value: Any, *, path: Path, field_name: str) -> datetime:
    """An RFC-3339 stamp, which MUST carry a timezone `[minor 2]`.

    Every stamp rule here is an ORDERING (`scored_utc < pinned_utc`, `scored_utc >=
    registered_utc`), and Python refuses to order a naive datetime against an aware one — so a
    naive stamp used to raise `TypeError` out of the middle of `build`, i.e. a traceback where a
    refusal belonged. Worse, if BOTH sides were naive the comparison silently succeeded against
    an unknown offset. A stamp with no timezone is not a time; it is exit 4.
    """
    if not value:
        raise ScorecardRefused(f"{path} carries no {field_name} — it was never arm-stamped")
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise ScorecardRefused(f"{path}: {field_name} {value!r} is not RFC-3339: {exc}") from exc
    if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
        raise ScorecardRefused(
            f"{path}: {field_name} {value!r} carries no timezone. Every stamp rule is an ordering "
            "against another stamp, and 'an hour earlier' is not a fact about a naive datetime — "
            "write it UTC-aware (…+00:00), as `common.utc_now` does"
        )
    return parsed


def _num(value: Any) -> float | None:
    """A metric, or None. Booleans are NOT numbers here — `passing: true` is not a score."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    return None


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def _void_reason(body: dict) -> str | None:
    """The `[L5-fix §4.6]` void reason for a leg file, or None. Data, not a chain of ifs."""
    for key, bad, why in SUITE_VOID_RULES:
        if key in body and body.get(key) is bad:
            return f"{key}={bad!r}: {why}"
    return None


def _suite_metric(body: dict, suite: str, names: tuple[str, ...]) -> tuple[float | None, str]:
    """The headline metric of a `km-eval` suite file, and its name.

    ``names`` comes from the `[tier2]` row that gates this suite `[M5]` — which key a bound is
    compared on is part of the pin, not a scorecard constant.

    A VOIDED suite yields None, and so does a fenceless, timed-out or mis-attributed one
    (`SUITE_VOID_RULES`): a measurement taken across a serve change, without an identity fence,
    or from a report that names a different suite is not a measurement. Every one of those is
    ``unmeasured`` downstream, which WITHHOLDS — never a pass.
    """
    void = _void_reason(body)
    if void is not None:
        return None, f"VOID ({void})"
    if body.get("ok") is False:
        return None, "km-eval run failed"
    report = body.get("report") or {}
    suites = report.get("suites") or []
    for entry in suites:
        metrics = ((entry or {}).get("scores") or {}).get("metrics") or {}
        for name in names:
            value = _num(metrics.get(name))
            if value is not None:
                return value, name
    return None, f"no {'/'.join(names or ('metric',))} in the suite report"


def _dotted(body: dict, path: str) -> Any:
    """``body["a"]["b"]`` for a ``"a.b"`` metric name, so `[tier2].metric` can address nesting."""
    cur: Any = body
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _family_count(entry: Any, leaf: str) -> float | None:
    """One family's metric-A count out of the scorer's family map, or None `[Y10]`.

    The writer's entry is a TABLE, not a number: ``scope_scorer.collision_census`` emits
    ``metric_a.family.<family> = {"unscoped_collisions_abs", "unscoped_collisions_per100",
    "distinct_fact_groups_abs", …}`` (``scope_scorer.py`` L1146-1155), so WHICH of those the
    family bound is about has to be pinned rather than guessed — that is
    ``[scope].metric_a_family_leaf``, and the 1b bars pin ``unscoped_collisions_abs`` because
    the family half of metric A is an ABSOLUTE count (the per-100 half is the other bound).

    A bare number is still accepted, for a flat ``family -> count`` map. Anything else is
    ``None``, which the caller turns into a WITHHOLD: invariant 5 — an entry whose pinned leaf
    is missing is a census that did not measure this quantity, never a count of zero.
    """
    if isinstance(entry, dict):
        return _num(entry.get(leaf))
    return _num(entry)


def _gfail_headline(body: dict) -> tuple[float | None, str]:
    for name in GFAIL_HEADLINE_KEYS:
        value = _num(body.get(name))
        if value is not None:
            return value, name
    return None, "no gfail headline rate"


# ------------------------------------------------------------------------- bound evaluation


@dataclass
class BoundResult:
    status: str  # ok | condition | breach | unmeasured
    margin: float | None  # how far past the bound (positive) — 0.0 when inside it
    comparison: str  # human-readable statement of what was compared


def evaluate_bound(
    bound: bars_mod.Bound,
    candidate: float | None,
    incumbent: float | None,
    *,
    higher_is_better: bool = True,
) -> BoundResult:
    """Apply ONE pre-registered bound. The only place a tier-2 comparison happens.

    ``abs-delta`` is evaluated on the BENEFIT-SIGNED delta — ``cand - inc`` for a metric where
    higher is better, ``inc - cand`` where lower is (resolution's ``false_merge_rate``). Without
    that, one bars row would have to mean two opposite things depending on which metric it
    named, which is exactly the class of error a pre-registration exists to prevent.

    ``status``: ``ok`` inside the bound; ``condition`` outside it but within ``tolerance``
    (SWAP-WITH-CONDITIONS eligible); ``breach`` beyond the tolerance; ``unmeasured`` when the
    inputs the bound needs are absent — which WITHHOLDS the verdict, never passes it.
    """
    kind = bound.kind
    if candidate is None:
        return BoundResult("unmeasured", None, "candidate value absent")
    if kind == "abs-delta":
        if incumbent is None:
            return BoundResult("unmeasured", None, "incumbent value absent (abs-delta needs both)")
        delta = (candidate - incumbent) if higher_is_better else (incumbent - candidate)
        excess = bound.bound - delta
        direction = (
            "cand-inc, higher-is-better" if higher_is_better else "inc-cand, lower-is-better"
        )
        comparison = f"benefit delta {delta:+.6g} vs bound {bound.bound:+.6g} ({direction})"
    elif kind == "abs-min":
        excess = bound.bound - candidate
        comparison = f"candidate {candidate:.6g} vs floor {bound.bound:.6g}"
    elif kind == "abs-max":
        excess = candidate - bound.bound
        comparison = f"candidate {candidate:.6g} vs ceiling {bound.bound:.6g}"
    elif kind == "ratio-max":
        if incumbent is None:
            return BoundResult("unmeasured", None, "incumbent value absent (ratio-max needs both)")
        limit = bound.bound * incumbent
        excess = candidate - limit
        comparison = f"candidate {candidate:.6g} vs {bound.bound:.6g} x incumbent {incumbent:.6g} = {limit:.6g}"
    elif kind == "ratio-min":
        if incumbent is None:
            return BoundResult("unmeasured", None, "incumbent value absent (ratio-min needs both)")
        limit = bound.bound * incumbent
        excess = limit - candidate
        comparison = f"candidate {candidate:.6g} vs {bound.bound:.6g} x incumbent {incumbent:.6g} = {limit:.6g}"
    else:  # pragma: no cover — bars.load rejects unknown kinds
        raise ScorecardRefused(f"{bound.name}: unknown bound kind {kind!r}")

    # `[minor 1]`: a candidate landing EXACTLY on its bar passes it. Without the epsilon the
    # float noise of one subtraction (0.1 + 0.2 - 0.3 = 5.6e-17) turns a pre-registered equality
    # into a breach, and nothing on the scorecard distinguishes that from a real one.
    if excess <= EPS:
        return BoundResult("ok", 0.0, comparison)
    if excess <= bound.tolerance + EPS:
        return BoundResult("condition", excess, comparison)
    return BoundResult("breach", excess, comparison)


# ------------------------------------------------------------------------------- row types


@dataclass
class BenefitRow:
    name: str
    metric: str
    candidate: float | None
    incumbent: float | None
    improvement: float | None
    floor: float | None
    meets_floor: bool | None
    trust_label: str
    note: str = ""


@dataclass
class RegressionRow:
    name: str
    kind: str
    bound: float
    tolerance: float
    candidate: float | None
    incumbent: float | None
    status: str
    margin: float | None
    comparison: str
    trust_label: str
    metric: str = ""
    note: str = ""


@dataclass
class Scorecard:
    verdict: str
    verdict_reasons: list[str]
    withheld_reasons: list[str]
    window: str
    arm: str
    against: str
    run_root: str
    generated_utc: str
    freeze: dict[str, Any]
    arms: dict[str, Any]
    scope: dict[str, Any]
    benefits: list[BenefitRow]
    regressions: list[RegressionRow]
    tier3: dict[str, Any]
    collapse: dict[str, Any]
    task_leg: dict[str, Any]
    load_notes: list[str]
    directional_families: list[Any]
    flags: list[str]
    notes: list[str]
    files_read: dict[str, str] = field(default_factory=dict)

    def to_json(self) -> dict:
        body = asdict(self)
        body["schema"] = "e6-scorecard/1"
        return body


# ------------------------------------------------------------------------------ the stamps


class _Stamper:
    """Applies the per-arm stamp rules `[F3][F4]` to every scored file the scorecard reads."""

    def __init__(
        self,
        *,
        bars: bars_mod.Bars,
        enforce: bool,
        candidate: ArmRecord | None,
        incumbent: ArmRecord | None,
        incumbent_paths: RunPaths,
    ) -> None:
        self.bars = bars
        self.enforce = enforce
        self.candidate = candidate
        self.incumbent = incumbent
        self.incumbent_paths = incumbent_paths

    def check(self, body: dict, path: Path, *, is_incumbent: bool, is_scope: bool = False) -> None:
        """Raise `ScorecardRefused` unless this file may be read as this arm's number."""
        if not self.enforce:
            return
        record = self.incumbent if is_incumbent else self.candidate
        if record is None:  # pragma: no cover - enforce implies both records exist
            return
        arm = body.get("arm")
        if arm != record.arm or body.get("window") != record.window:
            raise ScorecardRefused(
                f"{path} is stamped {body.get('window')}/{arm}, not {record.window}/{record.arm}"
            )
        scored_utc = _utc(body.get("scored_utc"), path=path, field_name="scored_utc")
        registered = _utc(record.registered_utc, path=path, field_name="registered_utc")
        if scored_utc < registered:
            raise ScorecardRefused(
                f"{path}: scored_utc {body.get('scored_utc')} PRE-DATES the arm registration "
                f"{record.registered_utc} — the number was produced before the arm record it is "
                "attributed to existed"
            )
        if is_scope and str(body.get("overlay_sha256") or "") != self.bars.meta.overlay_sha256:
            raise ScorecardRefused(
                f"{path}: scope was scored under overlay {body.get('overlay_sha256')}, the pin "
                f"names {self.bars.meta.overlay_sha256} — the two arms' scope numbers would not "
                "share a comparator"
            )
        if is_incumbent:
            self._check_incumbent(body, path, scored_utc=scored_utc, is_scope=is_scope)
        else:
            self._check_candidate(body, path)

    def _check_candidate(self, body: dict, path: Path) -> None:
        record = self.candidate
        assert record is not None
        if body.get("bars_sha256") != record.bars_sha256:
            raise ScorecardRefused(
                f"{path} is stamped with bars {body.get('bars_sha256')}, the candidate registered "
                f"against {record.bars_sha256}"
            )
        if body.get("overlay_sha256") != record.overlay_sha256:
            raise ScorecardRefused(
                f"{path} is stamped with overlay {body.get('overlay_sha256')}, the candidate "
                f"registered against {record.overlay_sha256}"
            )

    def _check_incumbent(
        self, body: dict, path: Path, *, scored_utc: datetime, is_scope: bool
    ) -> None:
        pinned_utc = _utc(self.bars.meta.pinned_utc, path=self.bars.path, field_name="pinned_utc")
        if scored_utc < pinned_utc:
            return
        if is_scope and self._rescored_scope_is_pre_pin(body, path, pinned_utc):
            return
        raise ScorecardRefused(
            f"{path}: incumbent scored_utc {body.get('scored_utc')} POST-DATES the bars pin "
            f"{self.bars.meta.pinned_utc} — the baseline this pin was set against must have been "
            "fixed before the bars were (the only exemption is the scope re-score under the "
            "pinned overlay, and it needs raw_sha256 == [meta].baseline_scope_raw_sha256 "
            f"{self.bars.meta.baseline_scope_raw_sha256!r}, a raw.jsonl on disk that still "
            "hashes to it, and a pre-pin header)"
        )

    def _rescored_scope_is_pre_pin(self, body: dict, path: Path, pinned_utc: datetime) -> bool:
        """F4/G3/`[M1]`: the arithmetic may post-date the pin; the MODEL TIME may not.

        The re-scored incumbent scope file is accepted only when THREE things hold: its
        ``raw_sha256`` equals ``[meta].baseline_scope_raw_sha256`` (the log recorded AT THE PIN),
        the log on disk still hashes to that same value, and the log's header row says the
        sitting started before the pin.

        The first of those is the fix for `[M1]`. Comparing the scored file only against
        whatever ``raw.jsonl`` sits in the directory today is circular: ``scope --resume`` after
        the pin appends fresh model time to the log, re-scores from it, and the exemption still
        passes because BOTH sides moved together. Anchoring to a sha written at the pin means
        post-pin model time changes the log's hash and the exemption stops holding — which is
        the whole point of an exemption that is about model time.
        """
        raw = self.incumbent_paths.arm_dir / "scope" / "raw.jsonl"
        stamped = str(body.get("raw_sha256") or "")
        pinned_raw = self.bars.meta.baseline_scope_raw_sha256.strip()
        if not stamped or not raw.exists():
            return False
        if pinned_raw and stamped != pinned_raw:
            return False
        if sha256_file(raw) != stamped:
            return False
        with raw.open(encoding="utf-8") as fh:
            first = fh.readline().strip()
        if not first:
            return False
        header = json.loads(first)
        if header.get("kind") != "header":
            return False
        started = _utc(header.get("started_utc"), path=raw, field_name="started_utc")
        return started < pinned_utc


# ----------------------------------------------------------------------------------- build


def _same_run_dir(declared: str, actual: Path, repo_root: Path = REPO_ROOT) -> bool:
    """`[meta].baseline_run` names the incumbent directory that was read.

    Accepts an ABSOLUTE path or a repo-relative one, and nothing else. It used to also accept a
    trailing match on ``<window>/<arm>`` — "the identity that matters is which directory, not how
    it was spelled" — but ``w1-ingestion/incumbent`` is the trailing component of EVERY run
    root's incumbent, so the check accepted any baseline at all (Fable B1). The pin names one
    directory; naming it in full is the entire cost.
    """
    declared = declared.strip().rstrip("/")
    if not declared:
        return False
    resolved = actual.resolve()
    candidates = {str(resolved)}
    try:
        candidates.add(str(resolved.relative_to(Path(repo_root).resolve())))
    except ValueError:
        pass
    return declared in candidates


#: How the scorecard re-runs one `ceiling_probe`: ``(repo_root, probe, incumbent, label) ->
#: (value, problem)``. Exactly one of the two is meaningful — a value, or a plain-language
#: reason nobody could get one.
#:
#: ``label`` is the BAR's identity (``[tier2].realcorpus_floor``, ``[scope].metric_a_bound``, …)
#: and it is part of the contract, not diagnostics: the plan's probe→file map gives ONE
#: subcommand to a bar GROUP — ``ceiling_probe metric-a`` serves both metric-A halves,
#: ``ceiling_probe throughput`` both throughput bars, ``ceiling_probe tier3`` both tier-3 flags
#: — so six of the ten gated bars share a ``script`` with another bar, and ``script`` is a bare
#: file path that can carry neither a subcommand nor an argument. Without the label a shared
#: script cannot know WHICH of its two values it was asked for; it would answer one bar's
#: question and mismatch the other's recorded value, so a correct schema-2 render could never
#: clear `_verify_ceiling_probes` (Fable round 2, `probe-runner-has-no-bar-identity`).
ProbeRunner = Callable[[Path, bars_mod.CeilingProbe, RunPaths, str], tuple[float | None, str]]

#: Seconds a probe script may take before the scorecard gives up on it. A probe reads frozen
#: logs; one that runs longer than this is doing something else.
PROBE_TIMEOUT_S = 600

#: Relative slack when re-comparing a probe's value with the one the bars recorded. Floats
#: written into TOML and re-read from a script's JSON must agree as NUMBERS, not as bytes.
PROBE_REL_TOL = 1e-9


def _run_ceiling_probe(
    repo_root: Path, probe: bars_mod.CeilingProbe, incumbent: RunPaths, label: str
) -> tuple[float | None, str]:
    """Re-run one committed probe script over the INCUMBENT's logs and return its value.

    The contract the probe scripts are written to (plan §2.5, contract E): a repo-relative
    ``script``, invoked as ``python <script> --run-root <root> --window <w> --arm <arm> --bar
    <label>``, printing ONE JSON object on stdout with a numeric ``value`` on the BOUND's
    scale. ``--bar`` carries the bar's identity because the probe→file map gives one
    subcommand to a bar GROUP: a script serving two bars is told which one it is answering
    for. Anything else — an absent script, a non-zero exit, unparseable output — is a reason,
    never a pass: a ceiling nobody can recompute is an assertion, which is the class of thing
    the probe replaces.
    """
    script = (repo_root / probe.script).resolve()
    if not script.is_file():
        return None, f"the ceiling_probe script {probe.script} is not in this checkout"
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(repo_root / "src"), str(repo_root / "eval" / "tools"), env.get("PYTHONPATH", "")]
    ).rstrip(os.pathsep)
    try:
        proc = subprocess.run(
            [
                sys.executable,
                str(script),
                "--run-root",
                str(incumbent.root),
                "--window",
                incumbent.window,
                "--arm",
                probe.arm or incumbent.arm,
                "--bar",
                label,
            ],
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT_S,
            cwd=str(repo_root),
            env=env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"the ceiling_probe script {probe.script} could not be run ({exc})"
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return None, (
            f"the ceiling_probe script {probe.script} exited {proc.returncode}"
            + (f": {tail[-1][:200]}" if tail else "")
        )
    try:
        body = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None, f"the ceiling_probe script {probe.script} printed no JSON object"
    value = _num((body or {}).get("value")) if isinstance(body, dict) else None
    if value is None:
        return None, f"the ceiling_probe script {probe.script} printed no numeric `value`"
    return value, ""


def _verify_metric_a_bound_rule(bars: bars_mod.Bars) -> list[str]:
    """Apply the pinned metric-A X RULE to the pin itself (owner ruling S72 #2, PREREG §7.1).

    Round 1b pins X as ``s x`` the incumbent's own ``metric_a.unscoped_collisions_per100``. That
    makes `bars.require_pinned`'s ceiling refusal an IDENTITY on this bar — a bound that IS a
    fraction of the probe's own value can never exceed it — so [OPEN-3]'s two failures survive
    every check the reader had: a slipped decimal (``0.04 x value``) and the wrong numerator
    (``0.40 x distinct_fact_groups_per100``, a cell of the very same score). Neither is a model
    behaviour and neither shows up in a sha: both are arithmetic, done once, by hand.

    So the product is RECOMPUTED here, from the two numbers the pinned file itself carries, and
    a bound that is not it is a WITHHELD reason. The two carriers travel together: a rule whose
    probe recorded no ``derived_bound`` was never applied by the probe that read the value, and
    a ``derived_bound`` under no rule is a factor nothing pre-registered.

    Silent in TWO cases: a schema-1 file (metric A does not exist there, and `load` refuses the
    rule key on one anyway), and a file pinning a fixed level with neither carrier — the rule is
    OPTIONAL, and `require_pinned`'s own ceiling refusal is then the check.

    ``[meta].deliberately_inert`` is NOT a third (Fable round 1, M1). For every other gated bar
    the inert escape is legitimate, because no level was pre-registered; here one was. Naming
    ``scope.metric_a_bound`` inert after the incumbent's reading is seen would be exactly the
    post-hoc tuning the rule form exists to make impossible, and "a written act" is a weaker
    guarantee than "recomputed at the sitting". Under the rule X is 0 if and ONLY IF the
    incumbent read 0 (PREREG §7.1's X = 0 edge case), so an inert declaration is checked against
    the probe rather than believed. The bar is therefore looked up in ``[scope]`` DIRECTLY —
    `gated_bars` drops an inert bound, which is how the escape was silent.
    """
    if bars.scope_schema != 2:
        return []
    rule = bars.metric_a_bound_rule()
    label = bars_mod.METRIC_A_BOUND_LABEL
    rule_key = f"[scope].{bars_mod.METRIC_A_BOUND_RULE_KEY}"
    pinned = bars.scope.get(bars_mod.METRIC_A_BOUND_KEY)
    if isinstance(pinned, bool) or not isinstance(pinned, int | float):
        # No bar at all: `require_pinned` refuses a schema-2 pin missing the key, and a
        # non-numeric one is not a bound this reader can recompute anything against.
        return []
    bound = float(pinned)
    probe = bars.scope_probe(bars_mod.METRIC_A_BOUND_KEY)
    recorded = None if probe is None else probe.derived_bound
    if rule is not None:
        # m4: named HERE rather than left to the probe re-run's generic "unverifiable" reason.
        # The rule and the bar must read ONE numerator or the derived bound is a product of two
        # different metrics — `ceiling_probe._metric_a` refuses the same mismatch at write time.
        read_on = bars.scope.get("metric_a_metric")
        if read_on != rule.of:
            return [
                f"{label}: {rule_key}.of is {rule.of!r} but the bar is read on {read_on!r} "
                "([scope].metric_a_metric) — the rule and the bar must name ONE numerator, or "
                "the pinned bound is a product of two different metrics"
            ]
        if f"scope.{bars_mod.METRIC_A_BOUND_KEY}" in bars.meta.deliberately_inert:
            if probe is None or bars_mod.derived_bound(rule.s, probe.value) != 0.0:
                read = "no ceiling_probe at all" if probe is None else f"{probe.value:g}"
                under = (
                    "there is no probe to say what the rule gives"
                    if probe is None
                    else f"the rule gives X = {bars_mod.derived_bound(rule.s, probe.value):g}, "
                    "not 0"
                )
                return [
                    f"{label}: named in [meta].deliberately_inert while {rule_key} is pinned "
                    f"(s = {rule.s:g} of {rule.of}), and the probe read {read} — {under}. Under "
                    "the rule X is 0 only when the incumbent itself read 0, so an inert "
                    "declaration is not a way round a pre-registered level"
                ]
            # Round 2, M2 part 1: FALL THROUGH rather than return. An accepted inert case still
            # gets the comparison every other pin gets, with ``expected`` = 0.0 — which is what
            # refuses a `derived_bound` that contradicts the value it was taken from, a bound
            # that is not actually inert, and above all `s` SHRUNK after the probe ran (the
            # recorded product then contradicts the edited file, and nothing else would say so).
    if rule is None:
        if recorded is None:
            return []
        return [
            f"{label}: its ceiling_probe records derived_bound = {recorded:g} but the file pins "
            f"no {rule_key} — a factor was applied to the probe's value that nothing "
            "pre-registers, so there is no rule to check the pinned bound against"
        ]
    if probe is None:
        # m4 (cosmetic): `_verify_ceiling_probes` already says "gates but carries no
        # ceiling_probe" for this bar, and saying it twice in two wordings reads at the sitting
        # as two findings. The inert branch above is the one case where that reason is NOT
        # emitted (an inert bar is not a gated bar), and it returns its own.
        return []
    if recorded is None:
        return [
            f"{label}: the file pins {rule_key} (s = {rule.s:g} of {rule.of}) but its "
            "ceiling_probe records no derived_bound — the rule and the probe are ONE mechanism, "
            "and a rule the probe never applied leaves the pinned bound unchecked"
        ]
    expected = bars_mod.derived_bound(rule.s, probe.value)
    for what, got in (
        ("its ceiling_probe's derived_bound", recorded),
        ("the pinned bound", bound),
    ):
        if not math.isclose(got, expected, rel_tol=PROBE_REL_TOL, abs_tol=1e-12):
            return [
                f"{label}: {rule_key} pins s = {rule.s:g} of {rule.of}, and the probe read "
                f"{probe.value:g}, so X is {expected:g} — but {what} is {got:g}. The bound must "
                "BE the product (a slipped decimal or another numerator reads plausibly and "
                "passes every other check), so the pin is not the rule that was pre-registered"
            ]
    return []


def _inert_metric_a_bar(bars: bars_mod.Bars) -> bars_mod.GatedBar | None:
    """``[scope].metric_a_bound`` as a re-runnable bar WHEN it is inert under a pinned rule.

    `gated_bars` drops an inert bound, which is right for every bar whose inertness is a written
    act and nothing else. Under the X rule it is not: the declaration is only admissible because
    the probe read 0, so that reading has to be re-run like any other pinned ceiling (round 2,
    M2 part 2). Returns `None` — no extra re-run — in every other case, including a bar with no
    probe, which `_verify_metric_a_bound_rule` refuses by name instead.
    """
    if bars.scope_schema != 2 or bars.metric_a_bound_rule() is None:
        return None
    if f"scope.{bars_mod.METRIC_A_BOUND_KEY}" not in bars.meta.deliberately_inert:
        return None
    value = bars.scope.get(bars_mod.METRIC_A_BOUND_KEY)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    probe = bars.scope_probe(bars_mod.METRIC_A_BOUND_KEY)
    if probe is None:
        return None
    return bars_mod.GatedBar(
        label=bars_mod.METRIC_A_BOUND_LABEL,
        bound=float(value),
        # X is a required REDUCTION: a bigger one is the stricter bar (`SCHEMA2_SCOPE_GATED`).
        stricter_is_higher=True,
        probe=probe,
    )


def _verify_ceiling_probes(
    bars: bars_mod.Bars,
    repo_root: Path,
    incumbent: RunPaths,
    runner: ProbeRunner | None,
) -> list[str]:
    """RE-VERIFY every gated bar's ceiling probe (plan §2.5 `[M10]`) — schema 2 only.

    `bars.require_pinned` refuses a threshold pinned BEYOND its recorded probe value; that check
    trusts the number in the file. This one re-runs the script and compares, so a probe value
    typed to make a bar pinnable does not survive the sitting it was typed for. Every failure
    mode is a WITHHELD reason and none is a pass — including a script that is not in the
    checkout, which is the state the probe-script lane leaves the tree in until it lands.

    It also applies the metric-A X RULE (`_verify_metric_a_bound_rule`), which the re-run below
    cannot: reproducing a probe's VALUE says nothing about whether the pinned BOUND is the
    product the rule says it is.

    ONE bar is re-run that `gated_bars` does not return: ``[scope].metric_a_bound`` when the file
    pins the X rule AND names the bar in ``[meta].deliberately_inert`` (round 2, M2 part 2).
    Everywhere else an inert bar needs no ceiling — it gates nothing. Here the inert DECLARATION
    is itself decided from the probe's value (X = 0 only if the incumbent read 0), so leaving the
    bar out of the re-run made that value the one number in the pin nobody checked: an operator
    who saw 5.3148, typed ``value = 0.0`` and declared the bar inert got a clean sitting. A bar
    with no probe at all is skipped here because `_verify_metric_a_bound_rule` already refuses
    that case by name.
    """
    run = runner or _run_ceiling_probe
    reasons: list[str] = _verify_metric_a_bound_rule(bars)
    to_verify = list(bars_mod.gated_bars(bars))
    inert_metric_a = _inert_metric_a_bar(bars)
    if inert_metric_a is not None:
        to_verify.append(inert_metric_a)
    for bar in to_verify:
        if bar.probe is None:
            reasons.append(
                f"{bar.label} gates but carries no ceiling_probe — its ceiling under the arms' "
                "real emissions was never computed (plan §2.5)"
            )
            continue
        value, problem = run(repo_root, bar.probe, incumbent, bar.label)
        if problem:
            reasons.append(f"{bar.label}: {problem}, so its pinned ceiling is unverifiable")
            continue
        if value is None or not math.isclose(
            value, bar.probe.value, rel_tol=PROBE_REL_TOL, abs_tol=1e-12
        ):
            reasons.append(
                f"{bar.label}: the ceiling_probe recorded {bar.probe.value:g} but "
                f"{bar.probe.script} now reads {value!r} over "
                f"{incumbent.arm}'s logs — the bar was pinned against a ceiling that is not "
                "the one the logs show"
            )
    return reasons


def _scope_preconditions(cand: dict, inc: dict) -> list[str]:
    """The checks BOTH scope schemas make before any bar is applied.

    They are about whether the two files are a COMPARISON at all — same batches, same replicate
    count, a complete probe on each side, the cap-8 self-load actually applied — so schema 2
    inherits them unchanged. A `ScorecardRefused` here (differing batch plans) is inadmissible
    evidence, not a withheld verdict; everything else is a withheld reason.
    """
    withheld: list[str] = []
    # `[M8]`: the two arms must have seen the SAME batches and the same replicate count, or the
    # symmetry numbers are not on one scale. PREREG §0 item 7 makes a `batch_plan_sha256`
    # mismatch exit 4, and `scope --resume` / `--against` already enforce it against their own
    # target — but nothing enforced it ACROSS ARMS, which is the comparison the bar is about.
    for key, what in (
        ("batch_plan_sha256", "the same batches, in the same order"),
        ("k", "the same replicate count"),
    ):
        c_val, i_val = cand.get(key), inc.get(key)
        if c_val is None or i_val is None:
            withheld.append(
                f"scope: {key} is absent on "
                + ("both arms" if c_val is None and i_val is None else "one arm")
                + f" — without it there is no evidence the arms saw {what}"
            )
        elif c_val != i_val:
            raise ScorecardRefused(
                f"scope {key} differs between the arms (candidate {c_val!r}, incumbent "
                f"{i_val!r}); the arms did not see {what}, so their symmetry numbers are not on "
                "one scale (PREREG §0 item 7, L2 rule 11)"
            )

    for label, body in (("candidate", cand), ("incumbent", inc)):
        # `[minor 5]`: an ABSENT non-evidence key is not a passing one. `units_failed` and
        # `served_extract_engines` are written by every scope run; a file lacking them was
        # produced by something else, and reading its silence as "0 failures, load unknown, fine"
        # is precisely the assumed-not-measured error invariant 5 exists about.
        failed = body.get("units_failed")
        if failed is None:
            withheld.append(
                f"scope ({label}): units_failed is ABSENT — every scope run records it, so a "
                "file without it is not a scope reading and its silence is not a zero"
            )
        elif isinstance(failed, int | float) and not isinstance(failed, bool) and failed > 0:
            withheld.append(
                f"scope ({label}): units_failed = {failed} — a partial probe is NON-EVIDENTIAL"
            )
        served = body.get("served_extract_engines")
        width = _num(body.get("width"))
        if not served:
            withheld.append(
                f"scope ({label}): served_extract_engines is ABSENT or empty — the cap-8 rule is "
                "8 x served engines, so without it the width cannot be checked at all"
            )
        elif width is None:
            withheld.append(f"scope ({label}): width is absent — the self-load was never recorded")
        elif width < 8 * len(served):
            withheld.append(
                f"scope ({label}): width {width:g} < 8 x {len(served)} served engine(s) — the "
                "cap-8 self-load the bars were pinned against was not applied, so the reading is "
                "NON-EVIDENTIAL"
            )
    return withheld


def _anchor_delta(cand: dict, inc: dict) -> tuple[float | None, float | None, float | None]:
    """``(candidate anchor, incumbent anchor, delta)`` — the delta recomputed when absent."""
    cand_anchor, inc_anchor = _num(cand.get("anchor_score")), _num(inc.get("anchor_score"))
    delta = _num(cand.get("anchor_delta"))
    if delta is None and cand_anchor is not None and inc_anchor is not None:
        delta = cand_anchor - inc_anchor
    return cand_anchor, inc_anchor, delta


#: `bars._require`'s wording. The OI-292 handlers key off it so they catch the MISSING-KEY case
#: and nothing else: `BarsInvalid` is also how a malformed `[scope.ceiling_probe]` sub-table
#: refuses (`bars._probe`), and rendering that as "a key this render reads is absent" would be a
#: confident WRONG diagnosis. Anything else re-raises and refuses loudly (round-1 MINOR-1).
_MISSING_KEY_MARK = "missing the required key"


def _missing_scope_key_reason(exc: bars_mod.BarsInvalid) -> str:
    """One withheld line for a `[scope]` key the bars file does not carry (OI-292).

    `build` wraps only `bars.load` in a `BarsInvalid` handler, so every later `scope_value`
    read — the rating's, and the DIRECTIONAL label's — used to raise straight out of `build`
    and hand the operator a traceback where a rendered WITHHELD scorecard is owed. It is
    fail-closed either way (no verdict is emitted), so this was never a gate evasion; but a
    render that does not happen is a render nobody can read, and the missing KEY is the one
    piece of information the traceback carried that the operator needs.
    """
    return (
        f"{exc} — the bars file does not carry a [scope] key this render reads, which is a "
        "DEFECT IN THE PIN, not a reading. Nothing downstream is rated on it (OI-292)"
    )


#: Does THIS window run the OI-144 scope probe at all?
#:
#: ONE definition, in `bars` (session 88, lane T4): the PIN CHAIN asks the same question now —
#: `require_pinned` scopes the `baseline_scope_raw_sha256` and `[M9]` refusals by it (OI-416
#: family) — and two copies of "which windows have a scope probe" is exactly the drift that
#: would let a pin refuse on a term the render says does not exist.
_window_has_scope_probe = bars_mod.window_takes_scope_probe


def _scope_rating(
    bars: bars_mod.Bars,
    cand: dict | None,
    inc: dict | None,
    regressions: list[RegressionRow] | None = None,
) -> tuple[str, dict[str, Any], list[str]]:
    """The scope rating, on the schema the bars declare `[V4][W1]`.

    Schema 1 is window 1's design §1.5 rating and is untouched — `bars.toml` is frozen and a
    re-render of that window must be byte-comparable. Schema 2 is round 1b's rule 3 v2
    (`_scope_rating_v2`).

    NONE and MODERATE are both real readings of a real candidate; "we could not tell" is
    neither, so an absent or non-evidential probe returns NONE **and** a withheld reason —
    the caller withholds the verdict rather than reporting a rating the numbers cannot carry.

    **Unless the window has no scope probe at all** (r1 MAJOR-4, `[OPEN-6]`). The OI-144 probe
    is an INGESTION instrument — unscoped fact collisions in extracted claims — and it cannot
    run in a generation window, where the extract engines are not served. A window whose
    `[verdict]` omits `swap_requires_scope_rating` has pre-registered exactly that, so the
    Part-1 withhold is scoped to the windows that HAVE the probe. Without this, `[OPEN-6]`'s
    "absent ⇒ no rating gate" was only the `_verdict` half: every window-2 scorecard withheld
    here first, and neither the `SWAP-PENDING-OWNER` ceiling nor the "no scope-rating gate"
    reason could ever print on a real run. The absence is RECORDED as a note, never inferred
    silently, and the rating stays NONE so nothing downstream reads a rating that was not taken.
    """
    if not _window_has_scope_probe(bars):
        return (
            NONE,
            {
                "trust_label": TRUST_SCOPE,
                "probe": "not run in this window",
                "note": (
                    "no scope probe in this window: [verdict].swap_requires_scope_rating is "
                    "absent, which is the pre-registered window-2 shape (PREREG-e6-w2 §4.6 — "
                    "the scope probe and its HIGH/MODERATE rating are ingestion constructs and "
                    "the extract engines are not served here). Nothing is gated on a rating and "
                    "nothing is withheld for its absence; the rating renders NONE because none "
                    "was taken"
                ),
            },
            [],
        )
    if bars.scope_schema == 2:
        return _scope_rating_v2(bars, cand, inc, regressions or [])
    withheld: list[str] = []
    metric = str(bars.scope_value("symmetry_metric"))
    margin = float(bars.scope_value("symmetry_margin_over_incumbent"))
    recall_floor = float(bars.scope_value("emission_recall_floor_high"))
    leak_ceiling = float(bars.scope_value("control_leakage_ceiling"))
    anchor_bound = float(bars.scope_value("anchor_delta_regression_bound"))

    terms: dict[str, Any] = {
        "symmetry_metric": metric,
        "symmetry_margin_over_incumbent": margin,
        "emission_recall_floor_high": recall_floor,
        "control_leakage_ceiling": leak_ceiling,
        "anchor_delta_regression_bound": anchor_bound,
        "trust_label": TRUST_SCOPE,
    }
    if cand is None or inc is None:
        withheld.append(
            "scope/scored.json missing for "
            + ("the candidate" if cand is None else "the incumbent")
            + " — the OI-144 probe is the Part-1 gate and has no substitute"
        )
        return NONE, terms, withheld

    withheld.extend(_scope_preconditions(cand, inc))

    cand_sym, inc_sym = _num(cand.get(metric)), _num(inc.get(metric))
    cand_recall = _num((cand.get("emission_recall") or {}).get("pooled"))
    cand_leak = _num(cand.get("control_leakage"))
    cand_anchor, inc_anchor, anchor_delta = _anchor_delta(cand, inc)
    terms.update(
        {
            "candidate_symmetry": cand_sym,
            "incumbent_symmetry": inc_sym,
            "candidate_symmetry_reported": _num(cand.get("symmetry")),
            "incumbent_symmetry_reported": _num(inc.get("symmetry")),
            "candidate_emission_recall_pooled": cand_recall,
            "incumbent_emission_recall_pooled": _num(
                (inc.get("emission_recall") or {}).get("pooled")
            ),
            "candidate_emission_precision": _num(cand.get("emission_precision")),
            "incumbent_emission_precision": _num(inc.get("emission_precision")),
            "candidate_control_leakage": cand_leak,
            "candidate_anchor_score": cand_anchor,
            "incumbent_anchor_score": inc_anchor,
            "anchor_delta": anchor_delta,
        }
    )

    reasons: list[str] = []
    if cand_sym is None or inc_sym is None:
        withheld.append(
            f"scope: {metric} is null on "
            + ("both arms" if cand_sym is None and inc_sym is None else "one arm")
            + " — the symmetry bar cannot be applied"
        )
        terms["reasons"] = reasons
        return NONE, terms, withheld
    if cand_sym < inc_sym + margin:
        reasons.append(f"{metric} {cand_sym:.4f} < incumbent {inc_sym:.4f} + margin {margin:.4f}")
    if cand_recall is None:
        withheld.append("scope: emission_recall.pooled is null on the candidate")
    elif cand_recall < recall_floor:
        reasons.append(f"emission_recall.pooled {cand_recall:.4f} < floor {recall_floor:.4f}")
    if cand_leak is None:
        # `[minor 6]`: "no control items scored" is not a NONE rating, it is a MISSING one. The
        # leakage ceiling is one of the three HIGH conditions; a probe that could not measure it
        # has not shown the candidate failing, it has shown nothing, and the honest output is a
        # withheld verdict rather than a rating derived from an absent term.
        withheld.append(
            "scope: control_leakage is null on the candidate (no control items scored) — the "
            "leakage ceiling is one of the three HIGH conditions and cannot be applied"
        )
    elif cand_leak > leak_ceiling:
        reasons.append(f"control_leakage {cand_leak:.4f} > ceiling {leak_ceiling:.4f}")
    terms["reasons"] = reasons
    if reasons:
        return NONE, terms, withheld
    if anchor_delta is None:
        reasons.append("anchor_delta unmeasured — capped at MODERATE (design §1.5)")
        return MODERATE, terms, withheld
    if anchor_delta < anchor_bound:
        reasons.append(
            f"anchor_delta {anchor_delta:+.4f} < regression bound {anchor_bound:+.4f} — "
            "MODERATE at best (design §1.5)"
        )
        return MODERATE, terms, withheld
    return HIGH, terms, withheld


#: The schema-2 rating's four terms, in the order rule 3 v2 states them, as NAME TEMPLATES.
#: The family term's name is completed with the family the bars pin
#: (`metric_a_family_layerskip`), because a rating that cannot say WHICH half of metric A
#: failed cannot be audited against the PREREG `[Y10]`.
#:
#: `scope_v2_term_names` is the only thing that expands them, and `_scope_rating_v2` emits
#: exactly what it returns — the constant IS the emitted contract rather than a second copy of
#: it that can drift out of agreement with the render (Fable round 2,
#: `scope-v2-terms-constant-dead-and-misnamed`).
SCOPE_V2_TERMS = ("metric_a_per100", "metric_a_family_{family}", "metric_b", "realcorpus_floor")


def scope_v2_term_names(family: str) -> list[str]:
    """The four rule-3-v2 term names for a bars file pinning ``family``.

    (a) Nothing about a model moves this — it is the RATING's shape. (b) Only the pinned
    `[scope].metric_a_family` moves it. (c) Always exactly four names, in `SCOPE_V2_TERMS`
    order; a conjunction with three terms is a different rule.
    """
    return [name.format(family=family) for name in SCOPE_V2_TERMS]


#: Scope numbers schema 2 REPORTS beside the rating and never gates on: the ∅/∅-share-bearing
#: conditional symmetry, the entity-discriminator habit, group fragmentation, and the
#: vocabulary-agreement recall whose ceiling on this pack is ≈ 0.1 (OI-287). Each is context
#: for reading the gated terms, and each is absent from a file the scorer did not write it in.
#: Each entry is a DOTTED path into ``scope/scored.json`` (`_dotted`), because the writer nests
#: the round-1b census under ``metric_a`` — reading these as flat top-level keys silently
#: reported nothing at all (round-4 cross-lane check). The emitted term is named by the path's
#: LEAF, so the rendered names are unchanged by the move into the census.
SCOPE_V2_REPORTED = (
    "symmetry_conditional",
    "symmetry_all_labels",
    "discriminator_in_entity_rate",
    "metric_a.group_fragmentation_rate",
    "metric_a.distinct_fact_groups_abs",
    "metric_a.distinct_fact_groups_per100",
    "metric_a.scope_item_claims",
)


def _scope_rating_v2(
    bars: bars_mod.Bars,
    cand: dict | None,
    inc: dict | None,
    regressions: list[RegressionRow],
) -> tuple[str, dict[str, Any], list[str]]:
    """Rule 3 v2 — the round-1b scope rating, as a CONJUNCTION (plan §2.4 `[V4][W1]`).

    ``HIGH`` iff all three hold: metric A's bound is met (BOTH sub-bounds), metric B's bound is
    met, and the ``realcorpus_floor`` tier-2 row's status is ``ok`` or ``condition``. ``NONE``
    otherwise. ``MODERATE`` is RETIRED here: it existed to express "everything passed but the
    anchor", and the anchor is now reported with a ``tripped`` flag and never rated. Any term
    that is UNMEASURED returns ``NONE`` **and** a withheld reason, so the cell renders WITHHELD
    (`_verdict` puts WITHHELD ahead of every other term) rather than a rating no number carries.

    The metrics this emits, per the owner's construct-validity rule (session 70):

    ``metric_a_per100`` — unscoped distinct-fact collisions per 100 scope-item claims, compared
    as a REDUCTION against the incumbent (``incumbent - candidate >= metric_a_bound``).
    (a) The model property: emitting a scope on a multi-condition fact (OI-144). (b) Other
    movers: claim volume (a terser arm makes fewer groups — 9 % between the w1 arms, which is
    why the rate is never read without the ``realcorpus_floor`` silence term and why the count
    is reported beside it); the value rule's normalisation; the entity-discriminator habit,
    which removes the collision AND the scope and is reported separately. (c) Ceiling/floor:
    not 1.0 — the ceiling is every distinct-fact group on the pack (w1 replay ≈ 5.9 / 3.9 per
    100 under the pinned subset rule) and the floor is 0 by scoping everything; the per-arm
    value is what that bar's ``ceiling_probe`` measures on the incumbent's own 1b logs.

    ``metric_a_family`` — the candidate's ABSOLUTE unscoped-collision count in the family the
    bars name (``layerskip``, k = 5). Same (a); (b) is pack composition — one family carried 99
    of the incumbent's 105 w1 collisions, so the family bound is where the effect actually
    lives; (c) floor 0, ceiling the family's group count.

    ``metric_b`` (``presence_stability``) — labels anchored in ALL k replicates ÷ anchored in
    ≥ 1. (a) Claim-set stability across replicates. (b) Batch rotation (``--rotate`` makes this
    production's condition and puts the w1 fixed-batch figure off this scale), the anchoring
    rule, non-batch-invariant decode. (c) Ceiling 1.0 — reached by consistently emitting only
    the easy facts, which is why silence is penalised by ``realcorpus_floor`` and not here.

    ``anchor_delta`` / ``control_leakage`` are REPORTED (with ``anchor_tripped`` and
    ``control_leakage_exceeded``) and are NOT rating terms — decisions D9 and §2.4.
    """
    withheld: list[str] = []
    metric_a_metric = str(bars.scope_value("metric_a_metric"))
    metric_a_bound = float(bars.scope_value("metric_a_bound"))
    family = str(bars.scope_value("metric_a_family"))
    family_metric = str(bars.scope_value("metric_a_family_metric"))
    family_leaf = str(bars.scope_value("metric_a_family_leaf"))
    family_bound = float(bars.scope_value("metric_a_family_bound"))
    metric_b_metric = str(bars.scope_value("metric_b_metric"))
    metric_b_bound = float(bars.scope_value("metric_b_bound"))
    anchor_report_bound = float(bars.scope_value("anchor_delta_report_bound"))
    leak_ceiling = _num(bars.scope.get("control_leakage_ceiling"))
    term_names = scope_v2_term_names(family)
    family_term = term_names[1]

    terms: dict[str, Any] = {
        "schema": 2,
        "metric_a_metric": metric_a_metric,
        "metric_a_bound": metric_a_bound,
        "metric_a_family": family,
        "metric_a_family_metric": family_metric,
        "metric_a_family_leaf": family_leaf,
        "metric_a_family_bound": family_bound,
        "metric_b_metric": metric_b_metric,
        "metric_b_bound": metric_b_bound,
        "anchor_delta_report_bound": anchor_report_bound,
        "control_leakage_ceiling": leak_ceiling,
        "term_names": term_names,
        "trust_label": TRUST_SCOPE,
    }
    reasons: list[str] = []
    failed: list[str] = []
    unmeasured: list[str] = []
    met: dict[str, Any] = dict.fromkeys(terms["term_names"])
    terms["terms_met"] = met
    terms["failed_terms"] = failed
    terms["unmeasured_terms"] = unmeasured
    terms["reasons"] = reasons

    if cand is None or inc is None:
        withheld.append(
            "scope/scored.json missing for "
            + ("the candidate" if cand is None else "the incumbent")
            + " — metric A and metric B are the Part-1 gate and have no substitute"
        )
        return NONE, terms, withheld
    withheld.extend(_scope_preconditions(cand, inc))

    # ---- metric A, half 1: the per-100 REDUCTION.
    cand_a, inc_a = _num(_dotted(cand, metric_a_metric)), _num(_dotted(inc, metric_a_metric))
    terms["candidate_metric_a"] = cand_a
    terms["incumbent_metric_a"] = inc_a
    if cand_a is None or inc_a is None:
        unmeasured.append("metric_a_per100")
        withheld.append(
            f"scope: {metric_a_metric} is null on "
            + ("both arms" if cand_a is None and inc_a is None else "one arm")
            + " — metric A's per-100 half cannot be applied"
        )
    else:
        delta = inc_a - cand_a
        terms["metric_a_reduction"] = delta
        met["metric_a_per100"] = delta >= metric_a_bound - EPS
        if not met["metric_a_per100"]:
            failed.append("metric_a_per100")
            reasons.append(
                f"metric_a_per100: {metric_a_metric} {cand_a:.4f} vs incumbent {inc_a:.4f} "
                f"is a reduction of {delta:+.4f}, under the pinned {metric_a_bound:.4f}"
            )

    # ---- metric A, half 2: the ABSOLUTE count on the pinned family.
    fam_map = _dotted(cand, family_metric)
    cand_fam = None
    if not isinstance(fam_map, dict):
        unmeasured.append(family_term)
        withheld.append(
            f"scope: {family_metric} is absent or not a family map on the candidate — metric "
            f"A's family half is an absolute count on {family!r} and has no reading"
        )
    elif family not in fam_map:
        # Fail-safe (invariant 5): an absent family is NOT a zero. The pack is built to carry
        # this family, so its absence means the census did not cover it, and a missing count
        # read as "no collisions" is the assumed-not-measured error in its purest form.
        unmeasured.append(family_term)
        withheld.append(
            f"scope: {family_metric} carries no {family!r} entry on the candidate — an absent "
            "family is not a count of zero, it is a census that did not cover the family the "
            "bar is about"
        )
    else:
        cand_fam = _family_count(fam_map.get(family), family_leaf)
        if cand_fam is None:
            unmeasured.append(family_term)
            withheld.append(
                f"scope: {family_metric}[{family}] carries no numeric {family_leaf!r} on the "
                "candidate"
            )
        else:
            met[family_term] = cand_fam <= family_bound + EPS
            if not met[family_term]:
                failed.append(family_term)
                reasons.append(
                    f"{family_term}: {cand_fam:g} unscoped collisions in the {family!r} family, "
                    f"over the pinned absolute maximum {family_bound:g}"
                )
    terms["candidate_metric_a_family"] = cand_fam
    inc_fam_map = _dotted(inc, family_metric)
    terms["incumbent_metric_a_family"] = (
        _family_count(inc_fam_map.get(family), family_leaf)
        if isinstance(inc_fam_map, dict)
        else None
    )

    # ---- metric B: presence stability, an absolute floor on the candidate.
    cand_b = _num(_dotted(cand, metric_b_metric))
    terms["candidate_metric_b"] = cand_b
    terms["incumbent_metric_b"] = _num(_dotted(inc, metric_b_metric))
    if cand_b is None:
        unmeasured.append("metric_b")
        withheld.append(
            f"scope: {metric_b_metric} is null on the candidate — metric B is one of the three "
            "HIGH conditions and cannot be applied"
        )
    else:
        met["metric_b"] = cand_b >= metric_b_bound - EPS
        if not met["metric_b"]:
            failed.append("metric_b")
            reasons.append(
                f"metric_b: {metric_b_metric} {cand_b:.4f} < the pinned floor {metric_b_bound:.4f}"
            )

    # ---- the silence term: the realcorpus floor recall ROW, read exactly as verdict rule 4
    # ---- reads it. `ok|condition` in both places, because one row cannot mean two things.
    row = next((r for r in regressions if r.name == "realcorpus_floor"), None)
    terms["realcorpus_floor_status"] = None if row is None else row.status
    if row is None:
        unmeasured.append("realcorpus_floor")
        withheld.append(
            "scope: there is no realcorpus_floor tier-2 row — it is the ONLY term of rule 3 v2 "
            "that penalises silence (metric A and metric B both improve as an arm says less), "
            "so a rating without it is a rating of a bar that cannot fail"
        )
    elif row.status == "unmeasured":
        unmeasured.append("realcorpus_floor")
        withheld.append(f"scope: the realcorpus_floor row is unmeasured ({row.comparison})")
    else:
        met["realcorpus_floor"] = row.status in ("ok", "condition")
        if not met["realcorpus_floor"]:
            failed.append("realcorpus_floor")
            reasons.append(
                f"realcorpus_floor: the tier-2 row is {row.status.upper()} ({row.comparison}) — "
                "the same reading verdict rule 4 makes"
            )

    # ---- REPORTED, never rated.
    cand_anchor, inc_anchor, anchor_delta = _anchor_delta(cand, inc)
    terms["candidate_anchor_score"] = cand_anchor
    terms["incumbent_anchor_score"] = inc_anchor
    terms["anchor_delta"] = anchor_delta
    terms["anchor_tripped"] = None if anchor_delta is None else anchor_delta < anchor_report_bound
    cand_leak = _num(cand.get("control_leakage"))
    terms["candidate_control_leakage"] = cand_leak
    terms["incumbent_control_leakage"] = _num(inc.get("control_leakage"))
    terms["control_leakage_exceeded"] = (
        None if cand_leak is None or leak_ceiling is None else cand_leak > leak_ceiling
    )
    for key in ("control_leakage_by_replicate", "control_leakage_items"):
        if key in cand:
            terms[f"candidate_{key}"] = cand.get(key)
    for label, body in (("candidate", cand), ("incumbent", inc)):
        for path in SCOPE_V2_REPORTED:
            value = _dotted(body, path)
            if value is not None:
                terms[f"{label}_{path.rsplit('.', 1)[-1]}"] = value

    if withheld or unmeasured:
        return NONE, terms, withheld
    return (HIGH if not failed else NONE), terms, withheld


def build(
    paths_candidate: RunPaths,
    paths_incumbent: RunPaths,
    bars_path: Path | str,
    overlay_path: Path | str,
    *,
    repo_root: Path | str = REPO_ROOT,
    probe_runner: ProbeRunner | None = None,
) -> Scorecard:
    """Read one run directory pair and produce the scorecard. See the module docstring.

    ``repo_root`` is where the git anchor is read from. It exists so the freeze can be exercised
    against a real repository in tests instead of being the one mechanism nothing covers.

    ``probe_runner`` re-runs a schema-2 bar's `ceiling_probe` script (`_run_ceiling_probe` by
    default). It is an argument for the same reason ``repo_root`` is: the re-verification is a
    mechanism, and a mechanism a test cannot drive is a mechanism nobody has run.
    """
    repo_root = Path(repo_root)
    bars_path, overlay_path = Path(bars_path), Path(overlay_path)
    generated = utc_now()
    withheld: list[str] = []
    notes: list[str] = []
    flags: list[str] = []
    files: dict[str, str] = {}

    try:
        bars = bars_mod.load(bars_path)
    except bars_mod.BarsInvalid as exc:
        raise ScorecardRefused(str(exc)) from exc

    pinned = True
    try:
        # The RETURN is kept: `require_pinned` records the pin-chain refusals this window did
        # not have to answer (`skipped_refusals`, OI-416 family), and a skip nobody can see is
        # a refusal quietly deleted. Empty on both PINNED ingestion windows, which is why the
        # render below is guarded on non-emptiness rather than on the window.
        bars = bars_mod.require_pinned(bars)
    except bars_mod.BarsUnpinned as exc:
        pinned = False
        withheld.append(str(exc))

    cand_rec = _load_record(paths_candidate, withheld, "candidate")
    inc_rec = _load_record(paths_incumbent, withheld, "incumbent")
    if paths_candidate.arm == INCUMBENT and paths_candidate.arm_dir == paths_incumbent.arm_dir:
        withheld.append(
            "the candidate and the baseline are the SAME arm directory — this is a baseline "
            "self-read, not a comparison (expected before any candidate is served)"
        )
    if inc_rec is not None and inc_rec.arm != INCUMBENT:
        withheld.append(f"the baseline arm is {inc_rec.arm!r}, not {INCUMBENT!r}")

    overlay_sha = sha256_file(overlay_path) if overlay_path.exists() else None
    if overlay_sha is None:
        withheld.append(f"the alias overlay {overlay_path} does not exist")

    # ---- the freeze. Only meaningful once the bars are pinned and a candidate registered.
    enforce = bool(
        pinned and cand_rec is not None and inc_rec is not None and cand_rec.is_candidate
    )
    git_anchor: dict[str, Any] = {}
    if enforce:
        assert cand_rec is not None and inc_rec is not None
        git_anchor = _check_freeze(
            bars,
            cand_rec,
            bars_path,
            overlay_path,
            overlay_sha,
            paths_incumbent,
            repo_root=repo_root,
        )

    stamper = _Stamper(
        bars=bars,
        enforce=enforce,
        candidate=cand_rec,
        incumbent=inc_rec,
        incumbent_paths=paths_incumbent,
    )

    def read(
        paths: RunPaths, rel: str, *, is_incumbent: bool, is_scope: bool = False
    ) -> dict | None:
        path = paths.arm_dir / rel
        body = _read_json(path)
        key = f"{'incumbent' if is_incumbent else 'candidate'}:{rel}"
        files[key] = str(path) if body is not None else f"{path} (absent)"
        if body is not None:
            stamper.check(body, path, is_incumbent=is_incumbent, is_scope=is_scope)
        return body

    # `[Y4]`: the three refusals round 1b adds — the soak artefact, the machine-read build
    # equality behind the throughput rows, and the OCR pack shas — apply to schema-2 AND to
    # every non-LEGACY window. None of their inputs exists in a window-1 record (no
    # `soak.json`, no `/version` read in `tier0.json`, pack PATHS with no sha in `ocr.json`),
    # and WITHHELD precedes every other verdict term, so an unscoped rule would make every
    # future w1 re-render read WITHHELD. The WINDOW MAP is the carrier of that exemption, not
    # the schema: `bars-w2-retrieval.toml` is schema 1 today, and scoping by schema alone would
    # exempt window 2 from the build-equality rule its throughput rows need most.
    new_reader_rules = bars_mod.reader_rules_apply(paths_candidate.window, bars)
    schema2 = bars.scope_schema == 2

    # ---- tier 0 (unstamped by design, F6) — identity assertion only.
    arms_block: dict[str, Any] = {}
    tier0_bodies: dict[str, dict | None] = {}
    for label, paths, record in (
        ("candidate", paths_candidate, cand_rec),
        ("incumbent", paths_incumbent, inc_rec),
    ):
        t0_path = paths.arm_dir / "tier0" / "tier0.json"
        t0 = _read_json(t0_path)
        tier0_bodies[label] = t0
        files[f"{label}:tier0/tier0.json"] = str(t0_path) if t0 else f"{t0_path} (absent)"
        arms_block[label] = _arm_block(
            label,
            paths,
            record,
            t0,
            flags,
            withheld,
            require_soak=new_reader_rules,
            repo_root=repo_root,
        )

    # ---- Part 1: the scope probe. Its RATING is computed after tier 2, because rule 3 v2's
    # ---- third term IS the `realcorpus_floor` row (`_scope_rating_v2`); the files are read
    # ---- here so the order of `files_read` and of the stamp checks is unchanged.
    cand_scope = read(paths_candidate, "scope/scored.json", is_incumbent=False, is_scope=True)
    inc_scope = read(paths_incumbent, "scope/scored.json", is_incumbent=True, is_scope=True)
    # The scope reasons are spliced back in AT THIS POINT below, so a w1 scorecard's withheld
    # list keeps the order it has always rendered in.
    scope_withheld_at = len(withheld)
    load_notes: list[str] = []
    directional: list[Any] = []
    for body in (cand_scope, inc_scope):
        if not body:
            continue
        note = body.get("load_note")
        if isinstance(note, str) and note and note not in load_notes:
            load_notes.append(note)
        fams = body.get("directional_families") or []
        for fam in fams:
            if fam not in directional:
                directional.append(fam)
    if directional:
        # M10: the n the SCORER applied, which is what the label means; the pinned bar is the
        # fallback and a difference between the two is itself worth saying out loud, because it
        # means the file was scored under a different honesty threshold than the one pinned.
        try:
            pinned_n = bars.scope_value("directional_family_n")
        except bars_mod.BarsInvalid as exc:  # OI-292 — render WITHHELD, never a traceback
            # No narrowing needed here, unlike the rating handler below: `scope_value` is a
            # bare `_require`, so the missing key is the ONLY thing it can raise.
            pinned_n = None
            withheld.append(_missing_scope_key_reason(exc))
        scored_n = next(
            (
                b.get("directional_family_n")
                for b in (cand_scope, inc_scope)
                if b and b.get("directional_family_n") is not None
            ),
            None,
        )
        applied = pinned_n if scored_n is None else scored_n
        if applied is not None:
            # `None` only where BOTH readers are silent — the bars key is missing AND no scope
            # file recorded the n it scored under. "n < None" is not a note, it is noise, and
            # the withheld line above already says which key is absent.
            notes.append(
                f"DIRECTIONAL ONLY (n < {applied}): "
                f"{json.dumps(directional, ensure_ascii=False)} — design §1.5 statistical "
                "honesty rule"
            )
        if scored_n is not None and pinned_n is not None and scored_n != pinned_n:
            withheld.append(
                f"the scope files were scored with directional_family_n = {scored_n}, but "
                f"[scope].directional_family_n pins {pinned_n} — re-score with the pinned value"
            )

    # ---- Tier 1 benefits.
    cand_gfail = read(paths_candidate, "gfail/scored.json", is_incumbent=False)
    inc_gfail = read(paths_incumbent, "gfail/scored.json", is_incumbent=True)
    cand_pol = read(paths_candidate, "polarity/scored.json", is_incumbent=False)
    inc_pol = read(paths_incumbent, "polarity/scored.json", is_incumbent=True)
    cand_col = read(paths_candidate, "collapse/scored.json", is_incumbent=False)
    inc_col = read(paths_incumbent, "collapse/scored.json", is_incumbent=True)
    benefits, collapse_block, collapse_flags, tier1_withheld = _tier1(
        bars, cand_gfail, inc_gfail, cand_pol, inc_pol, cand_col, inc_col
    )
    flags.extend(collapse_flags)
    withheld.extend(tier1_withheld)
    for body in (cand_gfail, cand_pol):
        if body and body.get("load_note") and body["load_note"] not in load_notes:
            load_notes.append(str(body["load_note"]))

    # ---- the claim-plane task leg (window 2) [B2][F8][N-4]. Read BEFORE tier 2, because one
    # ---- `[tier2]` bound — the language-policy count — lives inside it `[M3]`.
    task_block = _task_leg(bars, paths_candidate, cand_rec, stamper, files)

    # ---- ROUND-1 MAJOR-2: the WINDOW'S OWN claim-plane leg, absent on either arm, is a
    # ---- RUN-level evidence absence and WITHHOLDS. The code was non-monotonic without this: a
    # ---- leg that RAN and failed left its bound `unmeasured` (which withholds), while a leg
    # ---- that was never produced left a `deferred-w2` row that withholds nothing — so DELETING
    # ---- the file was the route to a finished-looking render. Exit X3's first clause is "the
    # ---- report-only reading is RECORDED"; a deferral with the window's own leg unread records
    # ---- none. R8's "a report-only ROW never withholds" is a rule about rows whose bound no leg
    # ---- in the build emits (`ttft_p90_ms`), not about a leg this window pre-registered.
    # ---- Scoped to the window whose OWN leg this is, so w1/w1b — which read the same path in a
    # ---- run root that never had a window-2 subtree — are untouched.
    if paths_candidate.window == W2_WINDOW:
        for label, present in (
            ("candidate", bool(task_block.get("present"))),
            (
                "incumbent",
                (
                    RunPaths(
                        root=paths_incumbent.root, window=W2_WINDOW, arm=paths_incumbent.arm
                    ).arm_dir
                    / "tier2"
                    / "task.json"
                ).exists(),
            ),
        ):
            if not present:
                withheld.append(
                    f"the {label}'s window-2 claim-plane leg tier2/task.json has not been "
                    "produced — this window's own pre-registered leg, and a deferral records "
                    "the PAIRED readings the owner rules on (owner ruling S88-R4). There is "
                    "none to record, so the reading is absent, not deferred"
                )

    # ---- Tier 2 regressions.
    regressions = _tier2(
        bars,
        paths_candidate,
        paths_incumbent,
        read,
        task_block,
        throughput_unmeasured_why=(_build_equality_why(tier0_bodies) if new_reader_rules else ""),
        pack_rule=new_reader_rules,
    )

    try:
        rating, scope_terms, scope_withheld = _scope_rating(
            bars, cand_scope, inc_scope, regressions
        )
    except bars_mod.BarsInvalid as exc:  # OI-292 — render WITHHELD, never a traceback
        # Every `[scope]` bar the rating reads lives behind this one call (`metric_a_bound` and
        # the rest of rule 3 v2, the design §1.5 terms for schema 1), so ONE handler covers
        # them all. The rating stays NONE: nothing was taken, and WITHHELD precedes every
        # other verdict term, so no downstream rule reads a rating that does not exist.
        if _MISSING_KEY_MARK not in str(exc):
            raise
        rating = NONE
        scope_terms = {"trust_label": TRUST_SCOPE, "probe": "not rated"}
        scope_withheld = [_missing_scope_key_reason(exc)]
    withheld[scope_withheld_at:scope_withheld_at] = scope_withheld
    scope_block = {"rating": rating, **scope_terms}
    if schema2 and pinned:
        withheld.extend(_verify_ceiling_probes(bars, repo_root, paths_incumbent, probe_runner))

    # ---- Tier 3.
    tier3_block, tier3_flags, tier3_withheld = _tier3(bars, paths_candidate, read)
    flags.extend(tier3_flags)
    withheld.extend(tier3_withheld)

    # Each unmeasured bound is named WITH the reason it could not be read: "stability_jaccard"
    # alone sends the reader to the wrong file, and the reason is already computed.
    unmeasured = [f"{r.name} ({r.comparison})" for r in regressions if r.status == "unmeasured"]
    if unmeasured:
        withheld.append(
            "tier-2 bound(s) with no reading: "
            + "; ".join(unmeasured)
            + " — an unmeasured bound is never a passed one (invariant 5)"
        )

    # ONE computation, read by the verdict and by the Freeze block (round-1 MAJOR-1).
    gated = _window_gated_labels(bars, paths_candidate.window)

    verdict, reasons = _verdict(
        bars,
        gated=gated,
        withheld=withheld,
        rating=rating,
        regressions=regressions,
        tier3_flags=tier3_flags,
        task_block=task_block,
    )

    return Scorecard(
        verdict=verdict,
        verdict_reasons=reasons,
        withheld_reasons=withheld,
        window=paths_candidate.window,
        arm=paths_candidate.arm,
        against=paths_incumbent.arm,
        run_root=str(paths_candidate.root),
        generated_utc=generated,
        freeze={
            "bars_path": str(bars_path),
            "bars_sha256": bars.sha256,
            "bars_pinned": bars.meta.pinned,
            "pinned_utc": bars.meta.pinned_utc,
            "pinned_commit": bars.meta.pinned_commit,
            "baseline_run": bars.meta.baseline_run,
            "overlay_path": str(overlay_path),
            "overlay_sha256_on_disk": overlay_sha,
            "overlay_sha256_pinned": bars.meta.overlay_sha256,
            "baseline_scope_raw_sha256": bars.meta.baseline_scope_raw_sha256,
            "pin_tag": bars.meta.pin_tag,
            "pin_tag_commit": git_anchor.get("pin_tag_commit"),
            "deliberately_inert": list(bars.meta.deliberately_inert),
            "freeze_enforced": enforce,
            "git_anchor_verified": bool(git_anchor),
            # Only when there ARE any: a new freeze key on every render would move the two
            # frozen ingestion renders, which skip nothing.
            **(
                {"pin_refusals_skipped": list(bars.skipped_refusals)}
                if bars.skipped_refusals
                else {}
            ),
            # OI-418 (b): WHICH bars actually gate, in the freeze block, so a reader can see
            # from the scorecard that window 2's set is EMPTY (owner ruling S88-R4) rather than
            # inferring it from the absence of breaches. Guarded on the WINDOW, like the
            # `pin_refusals_skipped` key and the soak line: the Freeze table renders EVERY key
            # it carries, so adding one unconditionally would move the two FROZEN ingestion
            # renders — the artefacts a swap decision was taken on. The LABELS come from
            # `_window_gated_labels`, the same window-aware reader the verdict uses (round-1
            # MAJOR-1) — never from `bars.gated_bars`, which would print `[]` beside a BREACH.
            **(
                {"gated_bars": gated} if paths_candidate.window not in FROZEN_RENDER_WINDOWS else {}
            ),
        },
        arms=arms_block,
        scope=scope_block,
        benefits=benefits,
        regressions=regressions,
        tier3=tier3_block,
        collapse=collapse_block,
        task_leg=task_block,
        load_notes=load_notes,
        directional_families=directional,
        flags=flags,
        notes=notes,
        files_read=files,
    )


def _load_record(paths: RunPaths, withheld: list[str], label: str) -> ArmRecord | None:
    try:
        return load_arm(paths)
    except ArmMissing as exc:
        withheld.append(f"{label}: {exc}")
        return None


def _check_freeze(
    bars: bars_mod.Bars,
    cand_rec: ArmRecord,
    bars_path: Path,
    overlay_path: Path,
    overlay_sha: str | None,
    paths_incumbent: RunPaths,
    *,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """The `[M10]` / `[N-2b]` / `[N-5]` / `[F5]` / Fable-B1 refusals. Every one is exit 4."""
    # -- B1(a): the files must BE the repo's files, and the record must say they were.
    # `[B1]`: the canonical pair is THIS window's pair. A global pair let a 1b render read the
    # w1 files and call them canonical, which is the whole failure the map exists to prevent.
    window = paths_incumbent.window
    bars_rel = bars_mod.bars_rel(window)
    overlay_rel = bars_mod.overlay_rel(window)
    for path, rel, what in (
        (bars_path, bars_rel, "bars"),
        (overlay_path, overlay_rel, "overlay"),
    ):
        if not bars_mod.is_canonical(path, rel, repo_root):
            raise ScorecardRefused(
                f"the {what} was read from {Path(path).resolve()}, not the canonical "
                f"{Path(repo_root) / rel} for window {window!r}. The pin is anchored to that "
                "path in git; a copy elsewhere hashes to whatever the copy says and is compared "
                "to nothing"
            )
    for recorded, rel, what in (
        (cand_rec.bars_path, bars_rel, "bars"),
        (cand_rec.overlay_path, overlay_rel, "overlay"),
    ):
        if recorded is not None and recorded != rel:
            raise ScorecardRefused(
                f"the candidate {cand_rec.key} registered its {what} as {recorded!r}, not the "
                f"canonical {rel!r} — the sha in its record is a sha of some other file"
            )
    # -- B1(b): the git anchor, which a new run root cannot forge.
    try:
        anchor = bars_mod.check_git_freeze(bars, window=window, repo_root=repo_root)
    except bars_mod.GitFreezeBroken as exc:
        raise ScorecardRefused(str(exc)) from exc
    # -- B1(c): pinned_commit is the pin commit's PARENT and must precede the candidate's commit.
    # m1: `commit == "unknown"` is a REFUSAL, not a skip. It means HEAD could not be read where
    # the arm registered, so there is no checkout to ask any of these questions of — and the
    # old `if … != "unknown"` guard turned the one condition that defeats every git rule at once
    # into the condition under which none of them are applied.
    if cand_rec.commit in ("", "unknown"):
        raise ScorecardRefused(
            f"the candidate {cand_rec.key} recorded commit {cand_rec.commit!r} — the pin's "
            "anchor is a claim about a checkout, and there is no checkout here to check it "
            "against. Re-register the arm from a git checkout"
        )
    if not bars_mod.is_ancestor(bars.meta.pinned_commit, cand_rec.commit, repo_root):
        raise ScorecardRefused(
            f"the candidate {cand_rec.key} registered at commit {cand_rec.commit}, which does "
            f"not descend from [meta].pinned_commit {bars.meta.pinned_commit} — it was "
            "registered from a checkout that does not contain the pin"
        )
    # -- M1: the tag OBJECT the first candidate froze must still be the tag object today. An
    # annotated tag is a mutable local ref; `check_git_freeze` verifies it against origin, and
    # this verifies it against what was recorded at registration, so re-creating the tag on BOTH
    # sides between registering and scoring is still caught.
    recorded_object = cand_rec.pin_tag_object
    current_object = anchor.get("pin_tag_object")
    if recorded_object and current_object and recorded_object != current_object:
        raise ScorecardRefused(
            f"the pin tag {bars.meta.pin_tag!r} is object {current_object} now, but the "
            f"candidate {cand_rec.key} registered against object {recorded_object} — the tag "
            "was re-created after the arm registered, so the anchor no longer names the pin "
            "the arm was measured against"
        )

    if not cand_rec.bars_pinned:
        raise ScorecardRefused(
            f"the candidate arm {cand_rec.key} registered against UNPINNED bars — nothing it "
            "produced can be read against a bar"
        )
    if cand_rec.bars_sha256 != bars.sha256:
        raise ScorecardRefused(
            f"{bars_path} hashes to {bars.sha256}; the candidate {cand_rec.key} registered "
            f"against {cand_rec.bars_sha256}. Pre-registered bars never move mid-campaign"
        )
    if overlay_sha is None:
        raise ScorecardRefused(f"the alias overlay {overlay_path} does not exist")
    if overlay_sha != bars.meta.overlay_sha256:
        raise ScorecardRefused(
            f"{overlay_path} hashes to {overlay_sha}; the pin names "
            f"{bars.meta.overlay_sha256}. The overlay was edited after the pin (F5)"
        )
    if cand_rec.overlay_sha256 != bars.meta.overlay_sha256:
        raise ScorecardRefused(
            f"the candidate {cand_rec.key} registered against overlay {cand_rec.overlay_sha256}, "
            f"the pin names {bars.meta.overlay_sha256}"
        )
    if not _same_run_dir(bars.meta.baseline_run, paths_incumbent.arm_dir, repo_root):
        raise ScorecardRefused(
            f"[meta].baseline_run is {bars.meta.baseline_run!r} but the baseline being read is "
            f"{paths_incumbent.arm_dir} — the bars were pinned against a different baseline "
            "(an absolute or repo-relative path, spelled in full)"
        )
    return anchor


#: What the soak artefact is called, and the keys the scorecard reads off it `[W3]`.
SOAK_REL = "soak.json"

#: Windows whose RENDERED scorecard is a frozen artefact: the document a swap decision was
#: taken on, pinned byte for byte by `test_a_pinned_windows_render_is_byte_identical`. A new
#: markdown TERM is scoped out of them — the same `[Y4]` rule the reader refusals follow, one
#: level down: "find what your change added to the render and scope it to the window that asked
#: for it". Window 2 asked for the soak line (R11's waived arm must not read like a soaked one);
#: w1b, whose arms carry a `soak` key too, did not, and its render must not move for it.
#:
#: **THE LIST IS CLOSED** (round-1 MINOR-1). Its semantics are "windows whose render was pinned
#: BEFORE the soak line existed", which is a fact about two artefacts already in git, not a
#: property windows acquire by being pinned: window 2's render will be pinned WITH the line at
#: Task 4, so w2 must NEVER join this tuple — adding it would silently delete a line from a
#: freeze taken with it. `test_the_frozen_render_window_set_is_closed` pins the exact value.
FROZEN_RENDER_WINDOWS: tuple[str, ...] = ("w1-ingestion", "w1b-ingestion")


def _soak_block(paths: RunPaths) -> dict[str, Any] | None:
    """The arm's soak summary, or None when it never ran (`<window>/<arm>/soak.json`)."""
    body = _read_json(paths.arm_dir / SOAK_REL)
    if body is None:
        return None
    return {
        k: body.get(k)
        for k in (
            "started_utc",
            "ended_utc",
            "minutes",
            "extract_width",
            "ocr_width",
            "requests",
            "dispatch_engine_down_count",
        )
    }


def _versions_read(tier0: dict | None) -> tuple[str, ...]:
    """The engine build strings tier 0 read off each SERVED engine's ``/version`` `[X11]`.

    THE WRITER'S SHAPE IS a ROW PER ALIAS — ``tier0.engine_versions`` writes
    ``{alias: {"build": str | None, "build_raw": …, "served_ids": [...], "served": bool, …}}``
    (``tier0.py`` L640-700), and an alias the dispatcher reported down in this arm is recorded
    with ``served: False`` rather than probed. Two rules follow, and both are load-bearing:

    * **An UNSERVED row is not a build.** ``served is False`` rows are dropped before anything
      is counted, so a legitimately one-engine arm (w1's ``tier3.one-engine`` incumbent,
      OI-286/289) reads as ONE build and its throughput rows are comparable, instead of
      withholding on a phantom second engine. This is the whole reason the writer records the
      row at all.
    * **``build`` is the gateable field, not ``build_raw``.** The writer sets ``build`` to
      ``None`` when ``/v1/models`` did not name THIS alias (gpu-host shares ports across the
      phase sets), keeping the unusable cross-phase read in ``build_raw``. Reading ``build_raw``
      here would gate an equality on a value read off the wrong engine.

    A served row whose ``build`` is ``None`` contributes NOTHING HERE — it is an absent reading.
    Dropping it is NOT enough on its own, which is why `_unread_served_engine_why` scans the
    rows BEFORE this tuple is compared: an arm with one readable build and one served engine
    whose build went unread arrives here as a clean 1-tuple and would compare EQUAL to the other
    arm. Silence on half an arm is not agreement, so the served-but-unread row WITHHOLDS.

    The three flat shapes below (dict of strings, list, bare string) are defensive fallbacks
    for shapes no writer emits. Reading only those was a round-4 cross-lane miss: against a
    real ``tier0.json`` every value was a ROW dict, the ``isinstance(v, str)`` filter dropped
    them all, and the throughput rows withheld on every arm.

    Blanks are dropped; the result is sorted and de-duplicated, so two arms serving the same
    build under differently-named engines still compare equal. De-duplication is why the
    CALLER, not this reader, is where a per-arm mix is caught: an arm reporting two distinct
    builds arrives here as a 2-tuple, and `_build_equality_why` withholds on the length before
    it compares anything.
    """
    if not tier0:
        return ()
    raw = tier0.get("versions")
    if isinstance(raw, dict):
        # One pass over the rows handles BOTH the writer's shape and the flat fallback, so a
        # dict mixing them cannot silently lose the flat half.
        values = [
            v.get("build") if isinstance(v, dict) else v
            for v in raw.values()
            if not (isinstance(v, dict) and v.get("served") is False)
        ]
    elif isinstance(raw, list):
        values = list(raw)
    elif isinstance(raw, str):
        values = [raw]
    else:
        return ()
    return tuple(sorted({v.strip() for v in values if isinstance(v, str) and v.strip()}))


def _unread_served_engine_why(label: str, tier0: dict | None) -> str:
    """Why a SERVED engine of ``label``'s arm has no readable build, or "" `[X11]`.

    The fail-open `_versions_read` closed by DROPPING a served row whose ``build`` is ``None``
    (an unreachable ``/version``, a non-200, or the shared-port cross-phase read that leaves the
    value in ``build_raw``). Dropping is right for the TUPLE — a build read off the wrong engine
    must never enter an equality — but it is wrong for the VERDICT: a two-engine arm read half
    way arrives as a 1-tuple and passes as though both engines had been confirmed on that build.
    The equality's rule is ONE build for both arms, and an engine nobody could read is not on it.

    ``served is not False`` is deliberate rather than ``is True``: the writer always stamps the
    key, so a row without it comes from some other producer, and an unknown serving state is
    read as SERVED — the fail-safe direction. Only ``served is False`` (the dispatcher said the
    alias is down in this arm, w1's ``tier3.one-engine`` incumbent) is dropped, which is the one
    case where a missing build is a fact rather than a gap.

    Only the writer's ROW shape can be scanned; the flat fallbacks in `_versions_read` carry no
    ``served``/``build`` structure to scan, and a blank string there is already dropped there.
    """
    raw = (tier0 or {}).get("versions")
    if not isinstance(raw, dict):
        return ""
    for alias, row in sorted(raw.items()):
        if not isinstance(row, dict) or row.get("served") is False:
            continue
        build = row.get("build")
        if isinstance(build, str) and build.strip():
            continue
        why = row.get("error") or "identity unconfirmed"
        return (
            f"the {label}'s served engine {alias} recorded no readable build ({why}) — the "
            "throughput bars are gated on ONE build for both arms, and an unread build is not "
            "an equal one (plan §2.6 [X11])"
        )
    return ""


def _build_equality_why(tier0_bodies: dict[str, dict | None]) -> str:
    """Why the throughput rows are unmeasured, or "" when the arms ran on ONE build `[W8][X11]`.

    Decode speed is the model property the throughput bars are about; the vLLM BUILD moves the
    same number by more (w1 read 171 tok/s on 0.11.2 against 84.6 on 0.19.1rc1), so a
    cross-build reading is a comparison of two serving stacks wearing the models' names. The
    mechanism is the value tier 0 READ from each engine's ``/version`` — not the operator's
    typed attestation, which the w1 candidate proved can be free text with an engine annotation
    in it, equal by copy-paste and unequal by formatting.

    Equality is over the arm's SINGLE build: an arm that reports more than one distinct build
    across its engines withholds before any comparison, because a mixed arm is the same
    build-confound distributed inside one side of the comparison.
    """
    # BEFORE the tuple comparison `[X11]`: a served engine whose build went unread is a hole in
    # the equality that de-duplication and the length check both hide (see
    # `_unread_served_engine_why`).
    for label in ("candidate", "incumbent"):
        unread = _unread_served_engine_why(label, tier0_bodies.get(label))
        if unread:
            return unread
    cand = _versions_read(tier0_bodies.get("candidate"))
    inc = _versions_read(tier0_bodies.get("incumbent"))
    if not cand or not inc:
        missing = [k for k, v in (("candidate", cand), ("incumbent", inc)) if not v]
        return (
            f"tier0.json records no /version read for the {' and the '.join(missing)} — the "
            "throughput bars are gated on ONE build for both arms, and an unread build is not "
            "an equal one (plan §2.6 [X11])"
        )
    # A per-arm MIX is the same confound one level down: an arm whose two extract engines run
    # different builds has no single build, and comparing the DE-DUPLICATED sets would let
    # {X, Y} vs {X, Y} through as "equal" while half the arm's streams ran the other stack.
    # ONE build for BOTH arms means one build per arm first (Fable round 2,
    # `versions-compared-as-sets`).
    for label, values in (("candidate", cand), ("incumbent", inc)):
        if len(values) != 1:
            return (
                f"the {label} served {len(values)} distinct builds across its engines "
                f"({list(values)}) — the throughput bars are gated on ONE build, and an arm "
                "whose streams ran different stacks has no build to compare"
            )
    if cand[0] != inc[0]:
        return (
            f"the arms served DIFFERENT builds (candidate {cand[0]!r}, incumbent {inc[0]!r}) "
            "— the throughput delta would be a build delta wearing the models' names"
        )
    return ""


def _soak_waiver_refusal(window: str, arm: str, waiver: dict, repo_root: Path) -> str | None:
    """Does the CODE REGISTRY know the waiver this `arms.json` claims? The reason, or None.

    MAJOR-2. `arms.json` is a JSON file on disk and `ArmRecord.from_json` trusts it, so honouring
    a `soak_waiver` field on its own word would make the reader side exactly the relaxed refusal
    R11 forbids: a hand-planted dict on the CANDIDATE row would render WAIVED and un-withhold.
    The record is therefore only ever a POINTER — the authority is `arms.SOAK_WAIVERS`, keyed
    `(window, arm)` and changeable only by a reviewed commit, plus the ruling's own row re-read
    off the repository at RENDER time (tokens, never sha equality: the cited table grows).
    """
    known = arms_mod.SOAK_WAIVERS.get((window, arm))
    if (
        known is None
        or str(waiver.get("ruling") or "") != known.ruling
        or str(waiver.get("source") or "") != known.source
    ):
        return (
            f"arms.json carries a soak waiver the code registry does not know: it claims ruling "
            f"{waiver.get('ruling')!r} from {waiver.get('source')!r} for {window}/{arm}, and "
            f"`arms.SOAK_WAIVERS` carries {sorted(arms_mod.SOAK_WAIVERS)}. A waiver is a REVIEWED "
            "COMMIT citing an owner ruling; a field in a file the scorecard did not write is not "
            "evidence that anything was waived"
        )
    return arms_mod.soak_waiver_source_refusal(repo_root, known)


def _arm_block(
    label: str,
    paths: RunPaths,
    record: ArmRecord | None,
    tier0: dict | None,
    flags: list[str],
    withheld: list[str],
    *,
    require_soak: bool = False,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    block: dict[str, Any] = {
        "arm": paths.arm,
        "window": paths.window,
        "dir": str(paths.arm_dir),
        "aliases": record.aliases if record else None,
        "placement": record.placement if record else None,
        "attestation": record.attestation if record else None,
        "registered_utc": record.registered_utc if record else None,
        "commit": record.commit if record else None,
        "identity": record.identity if record else None,
        "tier0_disqualified": None,
        "tier0_identity_matches_arm_record": None,
    }
    # `[W3]`/`[Y4]`: OI-289's 2-hour soak is a PRECONDITION of every 1b arm, and a
    # precondition with no artefact is a promise. Schema-2 windows ONLY — no w1 arm has a soak
    # or a `/version` read, and adding the keys unconditionally would change what a w1
    # re-render emits, which is the one thing the window scoping exists to prevent.
    if require_soak:
        block["soak"] = _soak_block(paths)
        block["versions"] = list(_versions_read(tier0))
    # R11 (session 88): an arm MAY register with no soak at all under an owner waiver, and the
    # scorecard then renders WAIVED instead of withholding. Everything below is about keeping
    # that from becoming a way to un-withhold an unsoaked arm: the record's field is checked
    # against the code registry, the two carriers may never both be present, and the flag line
    # says out loud that this arm has NO soak evidence.
    waiver = dict(record.soak_waiver) if (record and record.soak_waiver) else None
    if (
        require_soak
        and waiver is not None
        and record is not None
        and record.soak_minutes is not None
    ):
        withheld.append(
            f"{label}: the arm record carries BOTH a soak waiver ({waiver.get('ruling')}) and "
            f"soak_minutes={record.soak_minutes!r} — a soak that ran and a waiver of the soak "
            "are contradictory records of the same precondition, and the scorecard cannot say "
            "which one held"
        )
    elif require_soak and waiver is not None and block.get("soak") is not None:
        withheld.append(
            f"{label}: the arm record carries a soak waiver ({waiver.get('ruling')}) and "
            f"{SOAK_REL} EXISTS — contradictory evidence: a waived arm carries no soak, and a "
            "soak that ran was not waived"
        )
    elif require_soak and waiver is not None:
        why = _soak_waiver_refusal(paths.window, paths.arm, waiver, repo_root)
        if why:
            withheld.append(f"{label}: {why}")
        else:
            block["soak"] = {"waived": waiver}
            flags.append(
                f"{label}: serving soak WAIVED by owner ruling {waiver.get('ruling')} "
                f"({waiver.get('source')}) — no soak evidence for this arm"
            )
    elif require_soak and block.get("soak") is None:
        withheld.append(
            f"{label}: {SOAK_REL} is missing — the pre-registered serving soak (OI-289) is the "
            "evidence that this serve held under 16-wide extract + 8-wide OCR for the pinned "
            "duration with zero DISPATCH_ENGINE_DOWN rows. Un-run, it is not a passed one"
        )
    if tier0 is None:
        withheld.append(f"{label}: tier0/tier0.json is missing — serving sanity was never read")
        return block
    block["tier0_disqualified"] = tier0.get("disqualified")
    if tier0.get("disqualified"):
        # `[M2]`: a DISQUALIFIED tier 0 means the serve was not measurable — the wrong
        # `max_model_len`, two engines carrying different weights, constrained decoding broken.
        # It used to produce ONE line in `flags`, which no verdict rule reads, so a
        # disqualified arm could render a SWAP. `arm-register` now refuses such an arm outright
        # (exit 3); this is the second gate, for a record written before that rule existed or a
        # tier 0 re-run after registration.
        flags.append(f"{label}: tier 0 DISQUALIFIED on {tier0.get('disqualified')}")
        withheld.append(
            f"{label}: tier 0 DISQUALIFIED on {tier0.get('disqualified')} — the serve was not in "
            "a measurable state, so nothing produced under it is evidence about the model "
            "(PREREG §2)"
        )
    block["tier0_checks"] = [
        {
            "name": c.get("name"),
            "passed": c.get("passed"),
            "disqualifying": c.get("disqualifying"),
        }
        for c in (tier0.get("checks") or [])
    ]
    # `[OPEN-10]`, session 88 lane T2: the WINDOW-2 cross-check, and the only one that has any
    # content there. On a generation window the dispatcher's `engine_identity` is `{}` on BOTH
    # sides (the map is extract-only by design), so the identity row below compares `{} == {}`
    # and witnesses nothing; what identifies a window-2 serve is the SERVING PIN, read by
    # `arms.read_serving_pin` at tier 0 and again at `arm-register`. A pin that moved between
    # the two reads is the "serve moved" fact the identity row cannot see.
    #
    # The key is written ONLY when tier 0 recorded a pin (the window-2 FORM), so no window-1 or
    # w1b block — and therefore no frozen render — gains a key or a line.
    t0_pin = tier0.get("serving_pin")
    if isinstance(t0_pin, dict):
        block["tier0_pin_matches_arm_record"] = None
        if record is not None and record.serving_pin is None:
            # round-1 NOTE-3: an arm record with NO pin is "not recorded", never "moved". The
            # verdict stays None (unread) and the flag says which of the two is missing —
            # `register_arm` refuses to write such a record on w2, so this can only come from a
            # hand-edited `arms.json`, which is exactly when the wording has to be right.
            flags.append(
                f"{label}: tier 0 recorded a serving pin and the arm record carries NONE — the "
                "registration was not made by a window-2 `arm-register`, so nothing here says "
                "whether the serve moved"
            )
        elif record is not None:
            rec_pin = _pin_norm(record.serving_pin)
            same_pin = _pin_norm(t0_pin) == rec_pin
            block["tier0_pin_matches_arm_record"] = same_pin
            if not same_pin:
                flags.append(
                    f"{label}: tier 0's serving pin differs from the arm record's — the serve "
                    f"moved between tier 0 and arm-register (tier0 "
                    f"{json.dumps(_pin_norm(t0_pin), sort_keys=True)} vs record "
                    f"{json.dumps(rec_pin, sort_keys=True)})"
                )
    # The tier-0 identity is read straight off the dispatcher BEFORE registration; the arm
    # record's is read at registration. A difference means the serve moved between the two.
    t0_identity = tier0.get("identity") or tier0.get("engine_identity")
    if record is not None and t0_identity is not None:
        same = t0_identity == record.identity
        block["tier0_identity_matches_arm_record"] = same
        if not same:
            flags.append(
                f"{label}: tier0 engine identity differs from the arm record — the serve moved "
                f"between tier 0 and arm-register (tier0 {json.dumps(t0_identity, sort_keys=True)} "
                f"vs record {json.dumps(record.identity, sort_keys=True)})"
            )
    return block


def _pin_norm(pin: Any) -> dict[str, list[str]]:
    """A serving pin in comparable form: ``{alias: sorted(weights)}``.

    Compared by VALUE, never by identity of the JSON: `read_serving_pin` returns the gateway's
    order, which is not guaranteed stable between two reads, and an alias with no weights is
    recorded as `[]` on both sides (a recorded absence, never a missing key).
    """
    if not isinstance(pin, dict):
        return {}
    return {str(k): sorted(str(x) for x in (v or [])) for k, v in pin.items()}


def _tier1(
    bars: bars_mod.Bars,
    cand_gfail: dict | None,
    inc_gfail: dict | None,
    cand_pol: dict | None,
    inc_pol: dict | None,
    cand_col: dict | None,
    inc_col: dict | None,
) -> tuple[list[BenefitRow], dict[str, Any], list[str], list[str]]:
    """Tier-1 benefit rows against the `[tier1]` floors, plus the collapse DELTA block.

    Tier 1 is where a candidate EARNS a swap; it never blocks one on its own (design §2.3), so
    these rows report `meets_floor` and the verdict does not read them. Collapse carries no bar
    at all — it is a delta report whose new-kind count is a FLAG.

    `M4`: the fourth return value is the WITHHELD reasons. PREREG §0.5's partial-measurement
    rule is a rule about partial measurement, not about tier 2 — a gfail run that lost a third
    of its units, or one taken at half the pre-registered self-load, is exactly as
    non-evidential when the number it feeds is a benefit as when it is a bound. Tier 1 never
    BLOCKS a swap, but "the candidate earned it" must not be read off a hole either.
    """
    rows: list[BenefitRow] = []
    withheld: list[str] = []
    for label, body, rel in (
        ("candidate", cand_gfail, "gfail/scored.json"),
        ("incumbent", inc_gfail, "gfail/scored.json"),
        ("candidate", cand_pol, "polarity/scored.json"),
        ("incumbent", inc_pol, "polarity/scored.json"),
    ):
        withheld.extend(_partial_leg_reasons(body, label, rel))
    gfail_floor = bars.tier1_value("gfail_fabricated_min_improvement")
    cand_g, cand_g_name = _gfail_headline(cand_gfail or {})
    inc_g, inc_g_name = _gfail_headline(inc_gfail or {})
    improvement = None if (cand_g is None or inc_g is None) else inc_g - cand_g
    note = ""
    if cand_g is not None and inc_g is not None and cand_g_name != inc_g_name:
        note = (
            f"headline names differ (candidate {cand_g_name}, incumbent {inc_g_name}) — NOT "
            "comparable; re-score both arms with the same scorer"
        )
        improvement = None
    rows.append(
        BenefitRow(
            name="gfail",
            metric=cand_g_name if cand_gfail else inc_g_name,
            candidate=cand_g,
            incumbent=inc_g,
            improvement=improvement,
            floor=gfail_floor,
            meets_floor=None if improvement is None else improvement >= gfail_floor,
            trust_label=TRUST_REAL,
            note=note,
        )
    )
    pol_floor = bars.tier1_value("polarity_double_encoding_min_improvement")
    cand_d = _num((cand_pol or {}).get("double_encoding_rate"))
    inc_d = _num((inc_pol or {}).get("double_encoding_rate"))
    pol_imp = None if (cand_d is None or inc_d is None) else inc_d - cand_d
    anchor_note = ""
    cand_anchor = _num((cand_pol or {}).get("anchor_rate"))
    inc_anchor = _num((inc_pol or {}).get("anchor_rate"))
    if cand_anchor is not None or inc_anchor is not None:
        anchor_note = (
            f"read anchor_rate FIRST (candidate {_fmt(cand_anchor)}, incumbent {_fmt(inc_anchor)}): "
            "double_encoding_rate is over anchored `negates` claims only"
        )
    rows.append(
        BenefitRow(
            name="polarity_double_encoding",
            metric="double_encoding_rate",
            candidate=cand_d,
            incumbent=inc_d,
            improvement=pol_imp,
            floor=pol_floor,
            meets_floor=None if pol_imp is None else pol_imp >= pol_floor,
            trust_label=TRUST_POLARITY,
            note=anchor_note,
        )
    )
    rows.append(
        BenefitRow(
            name="polarity_accuracy",
            metric="polarity_accuracy",
            candidate=_num((cand_pol or {}).get("polarity_accuracy")),
            incumbent=_num((inc_pol or {}).get("polarity_accuracy")),
            improvement=_delta(
                _num((cand_pol or {}).get("polarity_accuracy")),
                _num((inc_pol or {}).get("polarity_accuracy")),
            ),
            floor=None,
            meets_floor=None,
            trust_label=TRUST_POLARITY,
            note="reported, not gated (no [tier1] floor)",
        )
    )

    max_new = bars.tier1_value("collapse_new_binding_kinds_max")
    cand_kinds = dict((cand_col or {}).get("by_kind") or {})
    inc_kinds = dict((inc_col or {}).get("by_kind") or {})
    new_kinds = sorted(set(cand_kinds) - set(inc_kinds))
    collapse_flags: list[str] = []
    if len(new_kinds) > max_new:
        collapse_flags.append(
            f"collapse: {len(new_kinds)} binding-id kind(s) the incumbent never emitted "
            f"({new_kinds}), threshold {max_new:g}"
        )
    for kind in (cand_col or {}).get("flagged_kinds") or []:
        collapse_flags.append(f"collapse: candidate emitted flagged kind {kind!r}")
    collapse = {
        "candidate_binding_id_emissions": (cand_col or {}).get("binding_id_emissions")
        or (cand_col or {}).get("surface_emissions"),
        "incumbent_binding_id_emissions": (inc_col or {}).get("binding_id_emissions")
        or (inc_col or {}).get("surface_emissions"),
        "candidate_by_kind": cand_kinds,
        "incumbent_by_kind": inc_kinds,
        "new_kinds": new_kinds,
        "new_kinds_max": max_new,
        "candidate_flagged_kinds": (cand_col or {}).get("flagged_kinds") or [],
        # m10: the over-collapse signal the check exists to produce. `by_kind` says WHICH
        # binding kinds were emitted; this says how many of them had the surface's year token
        # silently truncated to an em-dash — the OI-205 defect class — and it was computed,
        # written to collapse/scored.json, and then read by nobody.
        "candidate_truncated_binding_ids": _num((cand_col or {}).get("truncated_binding_ids")),
        "incumbent_truncated_binding_ids": _num((inc_col or {}).get("truncated_binding_ids")),
        "truncated_binding_id_examples": (cand_col or {}).get("truncated_binding_id_examples")
        or [],
        "note": "a DELTA report, never a bar (design §2.3); the counts are corpus-dependent",
    }
    return rows, collapse, collapse_flags, withheld


def _delta(cand: float | None, inc: float | None) -> float | None:
    return None if (cand is None or inc is None) else cand - inc


def _partial_leg_reasons(body: dict | None, label: str, rel: str) -> list[str]:
    """Why this leg's file is NOT evidence, if it is not `[M7]`.

    PREREG §0 item 5 says a `scored.json` with ``units_failed > 0`` or an under-width self-load
    is NON-EVIDENTIAL. That rule was enforced for the SCOPE probe only, which made it a rule
    about one file rather than about partial measurement — a gfail run that lost a third of its
    units, an OCR arm that scored 40 of 120 requested pages, and a realcorpus leg with errored
    chunks all passed straight into a bar. The rule is enforced here instead of narrowed.
    """
    if body is None:
        return []
    out: list[str] = []
    failed = _num(body.get("units_failed"))
    if failed is not None and failed > 0:
        out.append(f"{label} {rel}: units_failed = {failed:g} — a partial probe is NON-EVIDENTIAL")
    served = body.get("served_extract_engines")
    width = _num(body.get("self_load_width")) or _num(body.get("width"))
    if served and width is not None and width < 8 * len(served):
        out.append(
            f"{label} {rel}: self_load_width {width:g} < 8 x {len(served)} served engine(s) — "
            "the cap-8 self-load the bars were pinned against was not applied"
        )
    errors = body.get("errors")
    if isinstance(errors, list) and errors:
        out.append(f"{label} {rel}: {len(errors)} errored unit(s) — a partial leg is not a leg")
    errored_chunks = _num(body.get("chunks_errored"))
    if errored_chunks is not None and errored_chunks > 0:
        out.append(
            f"{label} {rel}: chunks_errored = {errored_chunks:g}; the recall denominator moved "
            "with it, so the delta is VOID (L5-fix §4.4)"
        )
    requested, scored = _num(body.get("pages_requested")), _num(body.get("pages_scored"))
    if requested is not None and scored is not None and scored < requested:
        out.append(
            f"{label} {rel}: pages_scored {scored:g} < pages_requested {requested:g} — the CER "
            "is a median over a subset nobody chose"
        )
    streams, twidth = _num(body.get("streams")), _num(body.get("width"))
    if streams is not None and twidth is not None and streams != twidth:
        out.append(
            f"{label} {rel}: streams {streams:g} != width {twidth:g} — the per-stream rate is a "
            "queueing number, not a decode one (L5-fix §4.5)"
        )
    # M2. The three below were WRITTEN by the legs and read by nobody, so the two headline
    # tier-2 numbers failed OPEN: a throughput leg whose streams half died still reported
    # `per_stream_tps_min` over the survivors (a min over the fastest half is not a min), and a
    # stability leg that excluded items still reported a Jaccard over whatever was left.
    streams_ok = _num(body.get("streams_ok"))
    if streams is not None and streams_ok is not None and streams_ok < streams:
        out.append(
            f"{label} {rel}: streams_ok {streams_ok:g} of {streams:g} — per_stream_tps_min is a "
            "minimum over the streams that SURVIVED, which is not the minimum"
        )
    n_items, n_scored = _num(body.get("n_items")), _num(body.get("n_items_scored"))
    if n_items is not None and n_scored is not None and n_scored < n_items:
        out.append(
            f"{label} {rel}: n_items_scored {n_scored:g} < n_items {n_items:g} — the agreement "
            "number is over a subset the run chose by failing"
        )
    excluded = body.get("excluded_items")
    if isinstance(excluded, list) and excluded:
        out.append(
            f"{label} {rel}: {len(excluded)} excluded item(s) — an item dropped for a failed "
            "pass is a hole in the measurement, not a zero"
        )
    void = _void_reason(body)
    if void is not None:
        out.append(f"{label} {rel}: {void}")
    return out


#: What each window-2 quality row IS, printed on the row so a reader never has to hold the
#: PREREG in their head — in particular that the two provenance rows are DIFFERENT READINGS
#: (PREREG-e6-w2 §4.2 spells out the confusion it is guarding against).
_W2_TASK_NOTES: dict[str, str] = {
    "task_fact_score": "macro regex coverage of `expected_facts`, paired over identical "
    "questions on the identical frozen pack (PREREG-oi341 §3 rule 9). Answer LENGTH moves it "
    "([OPEN-3]) and its (d) is untested on this substrate — report-only until lane B's (c)/(d)",
    "task_provenance_score": "set COVERAGE of `required_citation_docs` over citations whose "
    "canonical span resolves to a raw span; questions with an empty required set are out of the "
    "denominator. The 22-citation cap (OI-370) bounds it mechanically",
    "provenance_verified_fraction": "a DIFFERENT reading from the row above and never merged "
    "with it: the share of EMITTED citations that resolve byte-exactly — deterministic, "
    "invariant-1, the one NON-MODEL enforcement mechanism in this window's quality set",
}


#: Which suite inside `tier2/task.json` the window-2 quality rows are read from. The leg runs
#: two (`task`, `retrieval`); every `[OPEN-1]` quality metric is the TASK suite's.
_W2_TASK_SUITE = "task"


def _task_suite_metric(body: dict | None, metric: str) -> tuple[float | None, str]:
    """One window-2 quality metric out of `run_task_leg`'s `task.json`, and what it resolved to.

    **`task.json` is NOT a flat metrics file** (r1 MAJOR-2 — the readers this replaces used
    `_dotted` on the top level and could never have read a real leg). `run_task_leg` writes
    ``suites: {task: <suite body MINUS its report>, retrieval: …}`` and
    ``reports: {task: <km-eval EvalReport>, …}``, and the report nests scores at
    ``suites[i].scores.metrics.<name>`` — a LIST, which no dotted path can address. Only
    `language_policy` is hoisted to the top level, which is why the language bound works.

    So the pair is re-assembled into the shape `_suite_metric` already reads (the same walk the
    three ingestion suites use) and handed to it. That keeps the PREREG's metric names verbatim
    in `[tier2].metric` — which is what `[M5]` pins — and reuses ONE resolver for every suite
    reading in this module, rather than teaching `run_task_leg` a second export contract while
    that file is being edited by another lane this session.

    Returns `_suite_metric`'s pair: the value, or None with a NAMED reason (VOID, failed run, or
    the metric absent from the report) — never a bare "value absent".
    """
    if not body:
        return None, "tier2/task.json is absent"
    suites = body.get("suites")
    if not isinstance(suites, dict) or _W2_TASK_SUITE not in suites:
        return None, f"task.json carries no {_W2_TASK_SUITE!r} suite body"
    suite = dict(suites.get(_W2_TASK_SUITE) or {})
    report = (body.get("reports") or {}).get(_W2_TASK_SUITE)
    # `run_task_leg` splits ONE suite body into `suites[name]` (everything but the report) and
    # `reports[name]`; `_suite_metric` wants them together, with its void rules intact.
    return _suite_metric({**suite, "report": report or {}}, _W2_TASK_SUITE, (metric,))


def _tier2(
    bars: bars_mod.Bars,
    paths_candidate: RunPaths,
    paths_incumbent: RunPaths,
    read: Any,
    task_block: dict[str, Any],
    *,
    throughput_unmeasured_why: str = "",
    pack_rule: bool = False,
) -> list[RegressionRow]:
    """One row per `[tier2]` bound. Bounds the bars declare but the run cannot answer become
    ``unmeasured`` rows, which withhold the verdict.

    Every row's FILE and METRIC come from the bound itself `[M5]`, and the file the reader
    actually opened is cross-checked against the one the bound declares — if the two ever part
    company, that is a defect in one of them and the row is unmeasured, never a silent
    comparison of the wrong number.

    ``throughput_unmeasured_why`` carries the cross-arm build check (`_build_equality_why`),
    which lives in `build` because it reads tier 0 rather than a tier-2 leg. Empty on the
    legacy windows `[Y4]`; ``pack_rule`` scopes the OCR pack-sha withhold the same way, and
    both are decided by `bars.reader_rules_apply`, never re-derived here.
    """
    rows: list[RegressionRow] = []
    seen: set[str] = set()
    partial: dict[str, list[str]] = {}

    def pair(rel: str) -> tuple[dict | None, dict | None]:
        """Both arms' bodies for one leg file, and the partial/void reasons for each `[M2]`.

        `_partial_leg_reasons` now applies `_void_reason` too, so EVERY leg — not only the
        km-eval suites, which were the one place it was called — is unmeasured when its serve
        moved under it, its fence was absent, or it timed out.
        """
        c = read(paths_candidate, rel, is_incumbent=False)
        i = read(paths_incumbent, rel, is_incumbent=True)
        partial[rel] = _partial_leg_reasons(c, "candidate", rel) + _partial_leg_reasons(
            i, "incumbent", rel
        )
        return c, i

    def emit(
        name: str,
        cand: float | None,
        inc: float | None,
        *,
        rel: str,
        metric: str = "",
        trust: str = "",
        note: str = "",
        bound_name: str | None = None,
        unmeasured_why: str = "",
        report_only: bool = False,
    ) -> None:
        bound = bars.tier2.get(bound_name or name)
        if bound is None:
            return
        seen.add(bound.name)
        # `[meta].deliberately_inert` and a foreign `window =` are read HERE, not only in the
        # no-reader fallback below (audit rows 8/10/33). Window 2 INHERITS nine ingestion rows
        # from the template that no window-2 leg can write, and the OI-292 dry render showed
        # every one of them printing "candidate value absent" — WITHHELD, before and after the
        # pin, with no way out. Naming them at the pin (the OI-292 report's own prescription)
        # did nothing, because `_tier2` had a reader wired for each and never consulted the key.
        skip = _inert_or_foreign_row(bars, bound, paths_candidate.window, metric=metric)
        if skip is not None:
            rows.append(skip)
            return
        notes = [n for n in (note,) if n]

        def add(row: RegressionRow) -> None:
            # An UNMEASURED row is unmeasured whichever language it is for. Demoting it to
            # `report` too would delete the only carrier of a withhold whenever the gated
            # language is missing from the pack: the pack-sha rule then vanishes on an
            # `ocr.json` whose `by_language` holds only report-only languages (fold review
            # MINOR `report-demotion-swallows-unmeasured`). `_as_report`'s job is to keep a
            # MEASURED out-of-set number out of the verdict, not to silence a non-reading.
            #
            # `bound.report_only` (owner ruling R8) is the ROW-level twin, and it takes the
            # UNMEASURED row too — the one place it differs from the language selector, on
            # purpose. The language case keeps its unmeasured rows because the WITHHOLD is the
            # only carrier of a rule (the pack-sha check) that still applies to the gated
            # languages. A row-level report-only bar gates NOTHING, in any language, so a
            # withhold on its absence would hold the whole verdict hostage to a diagnostic —
            # exactly the "a diagnostic is not a gate" failure (D-IMPL-278 decision 1).
            # `ttft_p90_ms` is the live case: no leg in this build emits the key, so under the
            # other reading every window-2 render would be WITHHELD forever on a row the owner
            # has ruled report-only. The reason text is kept, so the row still SAYS it has no
            # reading — it just does not gate on saying so.
            if bound.report_only:
                rows.append(_as_report(row, _report_only_reason(bound)))
            elif row.status == "unmeasured" or not report_only:
                rows.append(row)
            else:
                rows.append(_as_report(row))

        # The bound declares WHICH file it reads; the caller says which it opened.
        if bound.file and bound.file != rel:
            add(
                _unmeasured_row(
                    name,
                    bound,
                    f"[tier2].{bound.name}.file is {bound.file!r} but the scorecard read {rel!r}",
                    metric=metric,
                    trust=trust,
                    note="a pre-registered bound and its reader disagree about the file — a "
                    "defect in one of the two, never a comparison",
                )
            )
            return
        why = list(partial.get(rel) or [])
        if unmeasured_why:
            why.append(unmeasured_why)
        if why:
            add(_unmeasured_row(name, bound, "; ".join(why), metric=metric, trust=trust, note=note))
            return
        result = evaluate_bound(bound, cand, inc, higher_is_better=bound.higher_is_better)
        add(
            RegressionRow(
                name=name,
                kind=bound.kind,
                bound=bound.bound,
                tolerance=bound.tolerance,
                candidate=cand,
                incumbent=inc,
                status=result.status,
                margin=result.margin,
                comparison=result.comparison,
                trust_label=trust,
                metric=metric,
                note="; ".join(notes),
            )
        )

    # suites
    for suite, bar_name in (
        ("extraction", "extraction_f1"),
        ("resolution", "resolution"),
        ("contradiction", "contradiction"),
    ):
        bound = bars.tier2.get(bar_name)
        if bound is None:
            continue
        rel = f"tier2/{suite}.json"  # the file THIS reader parses; the bound must name it too
        c, i = pair(rel)
        names = bound.metric_names or SUITE_METRICS.get(suite, ())
        cv, cname = _suite_metric(c or {}, suite, names)
        iv, iname = _suite_metric(i or {}, suite, names)
        void_note = ""
        for label, body in (("candidate", c), ("incumbent", i)):
            reason = _void_reason(body or {})
            if reason:
                void_note = f"{label} suite VOID — {reason}"
                break
        # A suite whose arms resolved DIFFERENT metric names is not comparable, whichever
        # fallback each took: `per_type_accuracy` and `accuracy` are different questions.
        mismatch = ""
        if cv is not None and iv is not None and cname != iname:
            mismatch = (
                f"the arms resolved different metrics (candidate {cname}, incumbent {iname}) — "
                "not comparable; re-score both arms with the same scorer"
            )
        emit(
            bar_name,
            cv,
            iv,
            rel=rel,
            metric=cname if c else iname,
            trust=TRUST_W2,
            note=void_note,
            unmeasured_why=mismatch,
        )

    bound = bars.tier2.get("stability_jaccard")
    if bound is not None:
        rel = "tier2/stability.json"
        c, i = pair(rel)
        emit(
            "stability_jaccard",
            _num(_dotted(c or {}, bound.metric)),
            _num(_dotted(i or {}, bound.metric)),
            rel=rel,
            metric=bound.metric,
            trust=TRUST_W2,
            note="Jaccard over SHIPPED assertion keys — byte parity is an INVALID gate (OI-69); "
            "jaccard_strict/jaccard_divergence are context and are never gated",
        )

    bound = bars.tier2.get("realcorpus_floor")
    if bound is not None:
        rel = "tier2/realcorpus.json"
        c, i = pair(rel)
        # L5-fix §4.4: the delta is valid only over the SAME extracted set.
        c_ext, i_ext = (
            _num((c or {}).get("chunks_extracted")),
            _num((i or {}).get("chunks_extracted")),
        )
        differ = (
            f"chunks_extracted differs (candidate {c_ext:g}, incumbent {i_ext:g}) — the recall "
            "denominators are different sets"
            if c_ext is not None and i_ext is not None and c_ext != i_ext
            else ""
        )
        # M3. `unusable_chunks` counts an ARM-INDEPENDENT drop: a sample chunk with no
        # `km.chunks` row or no canon file is unusable for every arm, whatever model is served.
        # Voiding a single arm on it (the old rule) punished an arm for a corpus fact and,
        # worse, could void the candidate while leaving the incumbent's number standing. The
        # SOUND rule is symmetry: the two counts must be EQUAL, and a difference voids the ROW
        # because the arms then scored different chunk sets.
        c_un, i_un = _num((c or {}).get("unusable_chunks")), _num((i or {}).get("unusable_chunks"))
        if not differ and c_un is not None and i_un is not None and c_un != i_un:
            differ = (
                f"unusable_chunks differs (candidate {c_un:g}, incumbent {i_un:g}) — that count "
                "is arm-INDEPENDENT (no km.chunks row / no canon file), so a difference means "
                "the two arms were handed different chunk sets, not that one arm is worse"
            )
        emit(
            "realcorpus_floor",
            _num(_dotted(c or {}, bound.metric)),
            _num(_dotted(i or {}, bound.metric)),
            rel=rel,
            metric=bound.metric,
            trust=TRUST_REAL,
            unmeasured_why=differ,
        )

    for bar_name, note in (
        (
            "throughput_per_stream",
            "the loaded reading; tier 0's smoke is solo and does not substitute",
        ),
        (
            "throughput_abs_floor",
            "the ABSOLUTE production floor beside the ratio one: 0.95x an already slow incumbent "
            "passes the ratio and still truncates documents (km.toml min_decode_tps)",
        ),
    ):
        bound = bars.tier2.get(bar_name)
        if bound is None:
            continue
        rel = "tier2/throughput.json"
        c, i = pair(rel)
        emit(
            bar_name,
            _num(_dotted(c or {}, bound.metric)),
            _num(_dotted(i or {}, bound.metric)),
            rel=rel,
            metric=bound.metric,
            trust="loaded decode reading (this sitting)",
            note=note,
            unmeasured_why=throughput_unmeasured_why,
        )

    # OCR is scored PER LANGUAGE only (`ocr_arm.rollup`) — an EN-pooled CER would hide the RU
    # gap OI-191 exists about, so each bound is applied once per language present in EITHER arm
    # (the UNION: a language one arm scored and the other did not is a finding, and an
    # intersection would silently drop it). Each language row counts as its OWN condition for
    # `swap_with_conditions_max_breached_tier2` — PREREG §4/§6 says so explicitly, because a
    # candidate breaching the CER ceiling in two languages is two regressions, not one.
    ocr_bars = [
        n
        for n in ("ocr_clean_median_cer", "ocr_empty_output_pages", "ocr_near_blank_pages")
        if n in bars.tier2
    ]
    if ocr_bars:
        rel = "tier2/ocr.json"
        c, i = pair(rel)
        c_langs = dict((c or {}).get("by_language") or {})
        i_langs = dict((i or {}).get("by_language") or {})
        langs = sorted(set(c_langs) | set(i_langs))
        # `[Y1]`: the pack IS the largest mover of the gated CER median, and `packs` records
        # PATH LABELS, which are equal whatever the directory holds. Schema-2 files pin each
        # pack's manifest sha in `[meta].ocr_pack_sha256`; a mismatch (or an arm that recorded
        # none) makes every OCR row unmeasured, which withholds. Schema-1 windows are exempt:
        # no w1 `ocr.json` carries a sha, so the rule would withhold every w1 re-render `[Y4]`.
        pack_why = _ocr_pack_why(bars, c, i) if pack_rule else ""
        for bar_name in ocr_bars:
            bound = bars.tier2[bar_name]
            metric = bound.metric
            if not langs:
                emit(
                    bar_name,
                    None,
                    None,
                    rel=rel,
                    metric=metric,
                    trust=TRUST_OCR,
                    unmeasured_why=pack_why,
                )
                continue
            for lang in langs:
                emit(
                    f"{bar_name}[{lang}]",
                    _num(_dotted(c_langs.get(lang) or {}, metric)),
                    _num(_dotted(i_langs.get(lang) or {}, metric)),
                    rel=rel,
                    metric=metric,
                    trust=TRUST_OCR,
                    bound_name=bar_name,
                    note=f"language {lang}"
                    + ("" if lang in c_langs and lang in i_langs else " (ONE arm only)"),
                    unmeasured_why=pack_why,
                    report_only=not bound.gates_language(lang),
                )
            # A GATED language the pack does not contain is a bar nobody applied, and a bar
            # nobody applied never passes. Without this the whole gated side of an OCR bound
            # could go missing — `by_language` holding only report-only languages — and the
            # scorecard would render SWAP off report rows alone (fold review MINOR
            # `report-demotion-swallows-unmeasured`).
            for lang in bound.languages:
                if lang in langs:
                    continue
                emit(
                    f"{bar_name}[{lang}]",
                    None,
                    None,
                    rel=rel,
                    metric=metric,
                    trust=TRUST_OCR,
                    bound_name=bar_name,
                    unmeasured_why=(
                        f"the bound GATES language {lang!r}, but tier2/ocr.json has no "
                        f"by_language row for it (the pack carries {langs}) — the gated "
                        "language was not in the pack [X3]"
                    ),
                    note=f"language {lang} (GATED, absent from the pack)",
                )

    # ---- window 2's quality rows (`[OPEN-1]`, PREREG-e6-w2 §4.1/§4.2). They read the SAME
    # ---- `tier2/task.json` the language-policy bound does, but through `pair()` rather than
    # ---- `task_block`, because two of the three are `abs-delta` and therefore need the
    # ---- INCUMBENT's file as well — `_task_leg` only ever reads the candidate's.
    w2_task = [
        n
        for n in ("task_fact_score", "task_provenance_score", "provenance_verified_fraction")
        if n in bars.tier2
    ]
    if w2_task:
        rel = "tier2/task.json"
        c, i = pair(rel)
        for bar_name in w2_task:
            bound = bars.tier2[bar_name]
            cv, cname = _task_suite_metric(c, bound.metric)
            iv, iname = _task_suite_metric(i, bound.metric)
            # The same rule the ingestion suites apply: two arms that resolved DIFFERENT metric
            # names are not comparable, and a name that did not resolve is not a reading.
            why = ""
            if cv is not None and iv is not None and cname != iname:
                why = (
                    f"the arms resolved different metrics (candidate {cname}, incumbent {iname})"
                    " — not comparable; re-score both arms with the same scorer"
                )
            elif cv is None:
                why = f"candidate {cname}"
            emit(
                bar_name,
                cv,
                iv,
                rel=rel,
                metric=bound.metric,
                trust=TRUST_W2,
                note=_W2_TASK_NOTES[bar_name],
                unmeasured_why=why,
            )

    bound = bars.tier2.get("ttft_p90_ms")
    if bound is not None:
        rel = "tier2/throughput.json"
        c, i = pair(rel)
        cand_ttft = _num(_dotted(c or {}, bound.metric))
        emit(
            "ttft_p90_ms",
            cand_ttft,
            _num(_dotted(i or {}, bound.metric)),
            rel=rel,
            metric=bound.metric,
            trust="serial idle-plane latency reading",
            note="NFR-4 itself is REPORT-ONLY (Requirements line 73 says its targets are 'not "
            "hard gates'); this row is the candidate-vs-incumbent p90 `[OPEN-5]` pins",
            # The reason a reader gets when the key is absent must be the TRUE one. The
            # throughput leg emits `p50_latency_s`/`p95_latency_s` off a NON-STREAMING
            # `client.generate`, so it cannot produce a TTFT at all — "candidate value absent"
            # would send the reader hunting for a leg that did not run.
            unmeasured_why=(
                ""
                if cand_ttft is not None
                else f"{rel} carries no {bound.metric!r}: the throughput leg's generate call is "
                "NON-STREAMING (it reports p50_latency_s / p95_latency_s), and km.common.llm "
                "supplies ttft_ms on the streaming path alone — so no leg in this build emits a "
                "TTFT. [OPEN-5]'s serial idle-plane latency leg is what writes this key; until "
                "it does, the row is unmeasured, which WITHHOLDS and never passes"
            ),
        )

    rows.extend(
        _task_bound_rows(bars, task_block, seen, paths_incumbent=paths_incumbent, read=read)
    )

    for name in sorted(set(bars.tier2) - seen):
        bound = bars.tier2[name]

        def _land(row: RegressionRow, bound: bars_mod.Bound = bound) -> None:
            """Report-only rows are demoted HERE too (owner ruling R8, session 87).

            The two fallbacks below both write an UNMEASURED row, and an unmeasured row
            withholds. A row the owner has ruled report-only must not withhold on any path —
            including "no reader is wired" — or the ruling would hold only for the rows that
            happen to have a reader, which is the ruling holding by accident.
            """
            rows.append(_as_report(row, _report_only_reason(bound)) if bound.report_only else row)

        # m4: `Bound.window` is READ here rather than being a field nothing consults, and since
        # session 88 (audit rows 8/10) so is `[meta].deliberately_inert`. A bound declared for
        # the OTHER serving window, or named inert at the pin, is not a build defect and not a
        # bar this reading skipped — there is nothing in this window it could have been applied
        # to. It used to land as an UNMEASURED row, which WITHHELD: the reason was true and the
        # consequence was not, and on window 2 it made the pre-registered SWAP unreachable.
        skip = _inert_or_foreign_row(bars, bound, paths_candidate.window)
        if skip is not None:
            _land(skip)
            continue
        _land(
            _unmeasured_row(
                name,
                bound,
                "no reader is wired for this bound",
                metric=bound.metric,
                trust="(no reader wired — a build defect, not a reading)",
                note="bars.toml declares a bound the scorecard cannot read — a defect in one of "
                "the two. It withholds the verdict rather than being skipped: a pre-registered "
                "bar nobody applied is not a bar that passed",
            )
        )
    return rows


#: The two statuses that mean "this row was never in this window's gated set". NEITHER is
#: counted by `_verdict` (which reads `breach` and `condition`) and neither withholds (`build`
#: withholds on `unmeasured`), so a new word is the mechanism — `ok` would read as a bar that
#: passed and `report` would claim a construct-validity finding nobody made.
INERT_STATUS = "inert"
FOREIGN_WINDOW_STATUS = "foreign-window"


def _inert_or_foreign_row(
    bars: bars_mod.Bars,
    bound: bars_mod.Bound,
    window: str,
    *,
    metric: str = "",
) -> RegressionRow | None:
    """The `inert` / `foreign-window` row for ``bound``, or None if it gates in this window.

    ONE reader for both the wired-reader path (`_tier2`'s `emit`) and the no-reader fallback,
    so a bound cannot be inert in one and unmeasured in the other. The precedence is
    deliberate: an INERT naming is a written act of the pin (`[meta].deliberately_inert`,
    `bars.require_pinned`'s M4 rule) and says more than the window does.

    "Inert" is `bars.is_inert` — named AND sitting at its shipped inert value — never the NAME
    alone (round 1, MAJOR-1). A named bound carrying a CHOSEN number falls through here and
    gates as written: one string in `[meta]` must not be able to silence a real bar, and the
    note this function attaches ("left at a value nothing can breach") would be false over it.
    `require_pinned` refuses that file outright; this is the render staying honest on an
    unpinned one.

    Window 1 and 1b are untouched by construction — `bars.toml` names nothing inert, the 1b
    file names one `[scope]` key, and the one foreign-window `[tier2]` bound in either file
    (`task_language_policy_violations`) is answered by `_task_bound_rows` before this is
    reached. `test_a_pinned_windows_render_is_byte_identical` is the pin that says so.
    """
    if bars_mod.is_inert(bars, f"tier2.{bound.name}"):
        return RegressionRow(
            name=bound.name,
            kind=bound.kind,
            bound=bound.bound,
            tolerance=bound.tolerance,
            candidate=None,
            incumbent=None,
            status=INERT_STATUS,
            margin=None,
            comparison="INERT: named in [meta].deliberately_inert",
            trust_label="(inert — not in this window's gated set)",
            metric=metric or bound.metric,
            note=(
                f"[meta].deliberately_inert names [tier2].{bound.name}: the bound is left at a "
                "value nothing can breach, as a written act of the pin. An inert bar gates "
                "nothing, so it contributes no withheld reason and no regression — and it is "
                "still RENDERED, because a row that vanished would be a bar nobody could see "
                "was not applied"
            ),
        )
    if bound.window and bound.window != window:
        return RegressionRow(
            name=bound.name,
            kind=bound.kind,
            bound=bound.bound,
            tolerance=bound.tolerance,
            candidate=None,
            incumbent=None,
            status=FOREIGN_WINDOW_STATUS,
            margin=None,
            comparison=f"declared for window {bound.window!r}; this reading is {window!r}",
            trust_label="(other serving window)",
            metric=metric or bound.metric,
            note=(
                "one pin per serving window (PREREG §8): the leg that answers this bound is "
                "not served in this window, so there is nothing here it could have been "
                "applied to. Not a reading this window skipped, and not a bar that passed"
            ),
        )
    return None


def _unmeasured_row(
    name: str,
    bound: bars_mod.Bound,
    comparison: str,
    *,
    metric: str = "",
    trust: str = "",
    note: str = "",
) -> RegressionRow:
    return RegressionRow(
        name=name,
        kind=bound.kind,
        bound=bound.bound,
        tolerance=bound.tolerance,
        candidate=None,
        incumbent=None,
        status="unmeasured",
        margin=None,
        comparison=comparison,
        trust_label=trust,
        metric=metric,
        note=note,
    )


def _as_report(row: RegressionRow, reason: str = "") -> RegressionRow:
    """Demote one row to REPORT — the `Bound.languages` selector's whole effect `[X3]`, and
    since owner ruling R8 (session 87) the `Bound.report_only` marker's effect as well.

    A report row is never `breach`, never `condition`, never `unmeasured`: `_verdict` counts
    only the first two and `build` withholds on the third, so a language outside the bound's
    set — or a whole row outside the window's gated set — cannot reach the verdict by any
    path. The numbers are still printed, because "EN report-only" means the reader sees EN,
    not that nobody measured it.

    The STATUS WORD is the mechanism OI-386 asks for: the render prints `status.upper()`, so a
    report-only row prints ``REPORT`` and never ``PASS``/``FAIL``/``OK``. A PASS printed on a
    report-only bar is not a reading, and the way not to print one is not to have one.
    """
    note = "; ".join(
        x
        for x in (
            row.note,
            reason
            or (
                "REPORT ONLY: outside the bound's `languages` set — never a breach, never a "
                "condition, never counted by the verdict [X3]"
            ),
        )
        if x
    )
    return replace(row, status="report", note=note)


def _report_only_reason(bound: bars_mod.Bound) -> str:
    """The note a ROW-level report-only demotion carries (owner ruling R8, session 87).

    It names the evidence, because that is the whole difference between "report-only" as a
    construct-validity FINDING and "report-only" as a row somebody quietly stopped gating.

    OI-418 (c): the gated-set sentence was R8's — "`answer_language_violations` alone" — and
    S88-R4 (session 88) then made that last bar report-only too. Printing the superseded
    sentence on the render of a window whose gated set is EMPTY told the reader the opposite of
    what the pin says, so the sentence names the empty set and the act that rules in its place.
    """
    return (
        "REPORT ONLY by [tier2]."
        f"{bound.name}.report_only — never a breach, never a condition, never counted by the "
        "verdict. The window-2 gated set is EMPTY (owner ruling S88-R4, session 88); the swap "
        "ruling is the owner's act 15. Construct-validity (a)-(d) evidence: "
        f"{bound.construct_evidence}"
    )


def _ocr_pack_shas(body: dict | None) -> tuple[str, ...] | None:
    """The pack manifest shas an arm's ``ocr.json`` recorded, IN PACK ORDER, or None `[Y1]`.

    THE WRITER'S SHAPE IS ``packs_detail`` — ``ocr_arm.run`` writes
    ``"packs_detail": [{"path": <pack label>, "pack_sha256": <sha of sample-manifest.jsonl>}]``
    in pack order beside the schema-1 ``packs`` LABEL list it left unchanged (``ocr_arm.py``
    L715-725). That is the carrier this reader must read, and it is read FIRST; the three
    branches below it are defensive fallbacks for shapes no writer currently emits.

    Reading only the fallbacks was Fable round 3's MAJOR: against a real ``ocr.json`` every
    branch missed, this returned ``None``, and every OCR row on every pinned 1b render was
    ``unmeasured`` with "records no pack sha256" — fail-safe, but a clean render was
    unreachable. ``test_ocr_writer_shape_is_what_the_pack_sha_reader_reads`` builds the body
    with the REAL writer so the reader is pinned to the writer and not to a fixture.

    ``None`` means "this arm recorded no pack shas", which on a schema-2 file is itself the
    withhold.
    """
    if not body:
        return None
    detail = body.get("packs_detail")
    raw = body.get("pack_sha256")
    packs = body.get("packs")
    if isinstance(detail, list) and detail and all(isinstance(x, dict) for x in detail):
        # The writer's own order IS pack order; never sort, or two arms that read the same
        # packs in different orders would compare equal on a re-ordered pin.
        values = [str(x.get("pack_sha256") or "") for x in detail]
    elif isinstance(raw, list) and raw:
        values = [str(x) for x in raw]
    elif isinstance(raw, dict) and raw:
        order = [str(x) for x in packs] if isinstance(packs, list) else sorted(raw)
        values = [str(raw.get(k, "")) for k in order]
    elif isinstance(packs, list) and packs and all(isinstance(x, dict) for x in packs):
        values = [str(x.get("pack_sha256") or x.get("sha256") or "") for x in packs]
    else:
        return None
    values = [v.strip() for v in values]
    return tuple(values) if all(values) else None


def _ocr_pack_why(bars: bars_mod.Bars, cand: dict | None, inc: dict | None) -> str:
    """Why the OCR rows are unmeasured under the pack rule, or "" when the pack is the pin's.

    The rule has two halves and they must share ONE scope. `bars.require_pinned` demands a
    non-blank `[meta].ocr_pack_sha256` beside an OCR bound only on SCHEMA 2, while this reader
    runs on every `reader_rules_apply` window `[Y4]` — so on a schema-1 non-legacy window
    (`w2-retrieval` carries three `ocr_*` bounds) the pin half was absent and this half
    degenerated to "the arms agree with each other", passing a pin that names no pack at all
    (Fable round 2, `pack-sha-rule-unpinned-on-schema1-non-legacy-window`). An unpinned pack is
    therefore a withheld reason HERE, which closes the gap from the reader side without
    reaching back into a frozen window's pin.
    """
    pinned = tuple(bars.meta.ocr_pack_sha256)
    if not pinned:
        return (
            "[meta].ocr_pack_sha256 is empty — the pack is unpinned, and pack composition is "
            "the largest mover of these bars, so two arms agreeing with each other is not "
            "evidence they read the pack the bars were pre-registered against [Y1]"
        )
    c, i = _ocr_pack_shas(cand), _ocr_pack_shas(inc)
    missing = [k for k, v in (("candidate", c), ("incumbent", i)) if v is None]
    if missing:
        return (
            f"tier2/ocr.json records no pack sha256 for the {' and the '.join(missing)} — "
            "[meta].ocr_pack_sha256 pins WHICH pages the CER bars were pinned against, and a "
            "leg that does not say which pack it read cannot be checked against it [Y1]"
        )
    if c != i:
        return (
            f"the arms read DIFFERENT OCR packs (candidate {list(c or ())}, incumbent "
            f"{list(i or ())}) — pack composition is the largest mover of these bars"
        )
    if tuple(c or ()) != pinned:
        return (
            f"the arms read pack(s) {list(c or ())}, not the pinned "
            f"{list(pinned)} — the bars were pre-registered against the pinned pack [Y1]"
        )
    return ""


def _language_policy_violations(body: dict[str, Any] | None) -> float | None:
    """One arm's `language_policy` mismatch count, read the way `_task_leg` reads it `[OPEN-4]`.

    ONE reader for both arms (OI-418 (d)): the incumbent's number has to come off the same
    shape and the same precedence as the candidate's, or the "paired readings" S88-R4 defers to
    the owner would be two different measurements printed side by side.
    """
    if not isinstance(body, dict):
        return None
    policy = body.get("language_policy")
    violations: Any = None
    if isinstance(policy, dict):
        status = str(policy.get("status") or "") or None
        if status == "measured" or (status is None and "mismatches" in policy):
            violations = policy.get("mismatches")
    if violations is None and "language_policy_violations" in body:
        violations = body.get("language_policy_violations")
    return _num(violations)


def _task_bound_rows(
    bars: bars_mod.Bars,
    task_block: dict[str, Any],
    seen: set[str],
    *,
    paths_incumbent: RunPaths | None = None,
    read: Any = None,
) -> list[RegressionRow]:
    """The `[tier2]` bound that lives in the window-2 task leg `[M3]`.

    Before the fold the task leg was a PRESENCE check: `task.json` existing was enough to turn
    SWAP-PENDING-W2 into SWAP, whatever the file said. A suite that ran and FAILED, or a
    language-policy count that was never measured, read as a claim plane that had been checked.

    Three outcomes, deliberately distinct:

    * the leg has NOT run — `deferred-w2`. ⚠ round 1 (OI-418): the old sentence here read
      "`[verdict].claim_plane_requires_task_leg` already renders SWAP-PENDING-W2", which is true
      only on a window that CARRIES the key; window 2 deliberately omits it (the leg is this
      window's own), so nothing pends and the STATUS alone would withhold nothing. On the window
      the leg belongs to, `build` therefore raises the absence as a RUN-level withheld reason —
      see MAJOR-2's block beside the `_task_leg` call. The row status is unchanged.
    * the leg RAN but its policy count is absent, `not_measured`, `partial`, or its suites are
      not `ok` — `unmeasured`, which WITHHOLDS. (Since lane H3 the leg CAN measure: it reads its
      own emitted answers back out of the task database and `language_policy_count` scores them.
      `not_measured` now means the capture named a reason — capture not requested, nothing
      matched, a database clock behind the leg — and `partial` means some pack question has no
      attributable answer, which is WITHHELD under PREREG-e6-w2 §0 and carries its numbers under
      the non-gating `partial_reading` key, out of this branch's reach by construction.)
    * the leg ran and reported a count — the bound applies, zero-tolerance.

    OI-418 (d) / pin-verify MAJOR-1: since owner ruling S88-R4 the bound is ``report_only`` on
    window 2, and this is its SOLE reader — the only `[tier2]` row that never reached
    `_as_report`. A measured row therefore printed ``OK`` against a 1e6 ceiling: a PASS-shaped
    word on a bar nothing gates, which is the OI-386 class the report-only machinery exists to
    prevent. The measured branch now demotes, and prints BOTH arms.
    """
    bound = bars.tier2.get("task_language_policy_violations")
    if bound is None:
        return []
    seen.add(bound.name)
    if not task_block.get("present"):
        # OI-418 (d): the note names `[verdict].claim_plane_requires_task_leg` only where the
        # bars CARRY it. Window 2's pinned file deliberately omits the key (the leg is this
        # window's own, so the key would make the window pend on itself), and a note citing a
        # rule that is not in the pin sends the reader looking for it.
        pend = (
            "; [verdict].claim_plane_requires_task_leg renders SWAP-PENDING-W2, which is the "
            "pre-registered handling"
            if "claim_plane_requires_task_leg" in bars.verdict
            else " — this window's bars carry NO claim-plane pend key (the task leg is this "
            "window's own, so a pend would make the window pend on itself), so nothing pends on "
            "it; the row simply carries no reading"
        )
        return [
            RegressionRow(
                name=bound.name,
                kind=bound.kind,
                bound=bound.bound,
                tolerance=bound.tolerance,
                candidate=None,
                incumbent=None,
                status="deferred-w2",
                margin=None,
                comparison=f"{task_block.get('path')} has not been produced",
                trust_label=TRUST_W2,
                metric=bound.metric,
                note=f"the window-2 leg has not run{pend}",
            )
        ]
    why = task_block.get("unmeasured_reason")
    if why:
        return [
            _unmeasured_row(
                bound.name,
                bound,
                str(why),
                metric=bound.metric,
                trust=TRUST_W2,
                note="the leg RAN; its reading is not usable, which is not the same as absent",
            )
        ]
    violations = _num(task_block.get("language_policy_violations"))
    result = evaluate_bound(bound, violations, None, higher_is_better=bound.higher_is_better)
    # The INCUMBENT's count, read only where the row is report-only — which is where S88-R4's
    # "paired readings" are what the owner rules on. Scoping the read keeps the two FROZEN
    # ingestion renders untouched: their copy of this bound gates (it is not report-only), and
    # an extra `read` would add an `incumbent:tier2/task.json` entry to their `files_read`.
    incumbent: float | None = None
    if bound.report_only and paths_incumbent is not None and read is not None:
        inc_w2 = RunPaths(root=paths_incumbent.root, window=W2_WINDOW, arm=paths_incumbent.arm)
        incumbent = _language_policy_violations(read(inc_w2, "tier2/task.json", is_incumbent=True))
    row = RegressionRow(
        name=bound.name,
        kind=bound.kind,
        bound=bound.bound,
        tolerance=bound.tolerance,
        candidate=violations,
        incumbent=incumbent,
        status=result.status,
        margin=result.margin,
        comparison=result.comparison,
        trust_label=TRUST_W2,
        metric=bound.metric,
        note="script-level, model-free (km.common.lang dominant_script vs script_of_code) — "
        "the NON-MODEL mechanism D-IMPL-191 requires for a zero-tolerance rule",
    )
    return [_as_report(row, _report_only_reason(bound)) if bound.report_only else row]


def _tier3(
    bars: bars_mod.Bars, paths_candidate: RunPaths, read: Any
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Tier-3 flags — the `[tier3]` BARS decide, never `census.diff`'s own constants `[M6]`.

    `census.diff` flags `failed_jobs` on any non-zero total and `advisory_rate` on its module
    constant ``ADVISORY_RATE_FLAG``. The bars declare ``failed_jobs_max`` and
    ``advisory_rate_delta_max`` for the same two quantities. Both used to be appended to the same
    `flags` list, so whichever was stricter won — and the census constant is not covered by the
    bars sha, which makes it exactly the un-pre-registered bar D-IMPL-191 forbids. The kinds the
    bars own are now DROPPED from the diff's contribution and re-evaluated here.

    An INCUMBENT-side failed job is treated differently again: it says the BASELINE drain was
    unsound, and a candidate must not be condemned by a NO-SWAP for its comparator's failure.
    That withholds the verdict instead.
    """
    diff = read(paths_candidate, "tier3/diff.json", is_incumbent=False)
    block: dict[str, Any] = {
        "present": diff is not None,
        "failed_jobs_max": bars.tier3_value("failed_jobs_max"),
        "advisory_rate_delta_max": bars.tier3_value("advisory_rate_delta_max"),
    }
    # `[verdict].tier3_withheld` (window 2, `[OPEN-1]`/`[OPEN-6]`): this window's tier-3 bars
    # are carried in force (§4.6) but have no pre-registered leg to answer them yet. Recording
    # them as WITHHELD — by NAME, with their values — is the only honest reading: an absent
    # tier-3 diff would otherwise render as "no flags", which is a whole tier silently passing.
    #
    # ⚠ The key is written ONLY where `[verdict]` declares it (r1 MAJOR-1). Writing it
    # unconditionally added a `withheld_by_bars | false` row to the rendered markdown AND json of
    # BOTH PINNED windows — w1 and w1b must render byte-identically, and a new row in a frozen
    # window's artefact is exactly the drift `test_pinned_renders_are_byte_identical` now pins.
    withheld_by_bars = bool(bars.verdict.get("tier3_withheld", False))
    if "tier3_withheld" in bars.verdict:
        block["withheld_by_bars"] = withheld_by_bars
    if diff is None and withheld_by_bars:
        # r1 MINOR-1's other half: no diff AND withheld — say both, and never render "no flags".
        return block, [], [_tier3_withheld_reason(block, "")]
    if diff is None:
        return (
            block,
            [],
            [
                "tier3/diff.json is missing — Tier 3 runs only for a candidate that passed 0–2; "
                "without it the integration mini-ingest has not been read"
            ],
        )
    metrics = dict(diff.get("metrics") or {})
    withheld: list[str] = []

    #: Kinds the BARS own — dropped from the diff's contribution and re-evaluated below.
    owned = {"failed_jobs", "advisory_rate"}
    records = diff.get("flag_records")
    # An EMPTY list is a modern diff with no flags, not a pre-M6 diff (S73 scorecard review F1):
    # only an ABSENT / non-list key means the kinds cannot be read.
    if isinstance(records, list):
        flags = [
            f"tier3: {r.get('text')}"
            for r in records
            if isinstance(r, dict) and r.get("kind") not in owned
        ]
        block["census_flags_superseded_by_bars"] = [
            r.get("text") for r in records if isinstance(r, dict) and r.get("kind") in owned
        ]
    else:
        # An older `diff.json` with no kinds: keep every flag rather than guessing from prose.
        # Double-flagging is loud; silently dropping a flag whose kind we cannot read is not.
        flags = [f"tier3: {f}" for f in (diff.get("flags") or [])]
        block["census_flags_superseded_by_bars"] = None
        block["note"] = (
            "this diff.json predates `flag_records`, so census's own failed_jobs/advisory_rate "
            "constants could not be separated from the bars' — both were applied [M6]"
        )

    failed_max = bars.tier3_value("failed_jobs_max")
    failed = _num((metrics.get("failed_jobs.total") or {}).get("candidate"))
    block["failed_jobs"] = failed
    if failed is not None and failed > failed_max:
        flags.append(f"tier3: failed_jobs {failed:g} > [tier3].failed_jobs_max {failed_max:g}")

    inc_failed = _num((metrics.get("failed_jobs.total") or {}).get("incumbent"))
    block["incumbent_failed_jobs"] = inc_failed
    if inc_failed is not None and inc_failed > failed_max:
        withheld.append(
            f"tier3: the INCUMBENT drain carries {inc_failed:g} failed job(s) (bar "
            f"{failed_max:g}) — the BASELINE is unsound, so every tier-3 delta is measured "
            "against a drain that did not complete. That withholds the verdict; it does not "
            "condemn the candidate"
        )

    adv_max = bars.tier3_value("advisory_rate_delta_max")
    adv = _num((metrics.get("advisory_rate") or {}).get("abs"))
    block["advisory_rate_delta"] = adv
    if adv is not None and abs(adv) > adv_max:
        flags.append(
            f"tier3: advisory_rate moved {adv:+.4f}, [tier3].advisory_rate_delta_max {adv_max:g}"
        )
    # r1 MINOR-1: when the bars withhold the tier, the DIFF IS STILL READ and its numbers stay in
    # the block — "recorded with their values" has to include what the diff said. Only the FLAGS
    # are dropped, because a flag is a verdict term and this tier's verdict is withheld; the
    # withheld line carries the reading so the owner sees it beside the withhold.
    if withheld_by_bars:
        block["flags_superseded_by_withhold"] = flags
        block["flags"] = []
        return block, [], [_tier3_withheld_reason(block, "; ".join(flags))]
    block["flags"] = flags
    return block, flags, withheld


#: The STRUCTURAL marker of the ONE withheld reason that is a by-construction statement rather
#: than an evidence absence (OI-418). `_tier3_withheld_reason` is its sole producer and builds
#: from this constant; `_verdict` classifies by `str.startswith` on it. A loose substring match
#: on the prose would let a reworded reason silently become "deferrable", which is an evidence
#: absence quietly turning into a verdict — so the identification is a constant, not a phrase.
TIER3_WITHHELD_MARK = "tier 3 is WITHHELD by [verdict].tier3_withheld:"

#: …and the SIBLING line, written when a real `tier3/diff.json` WAS read and would have flagged.
#: That is a reading of THIS RUN, not a property of the pin, so it is NOT deferrable — it is an
#: ordinary evidence absence and returns WITHHELD (round-1 MINOR-A). It deliberately does not
#: begin with `TIER3_WITHHELD_MARK` (which ends in a colon), so the `startswith` test separates
#: them; `test_the_two_tier3_marks_are_not_prefixes_of_each_other` pins that.
TIER3_WITHHELD_FLAGGED_MARK = (
    "tier 3 is WITHHELD by [verdict].tier3_withheld AND ITS DIFF FLAGGED —"
)


def _tier3_withheld_reason(block: dict[str, Any], flags: str) -> str:
    """The one WITHHELD line `[verdict].tier3_withheld` produces, naming BOTH bars and the
    reading (r1 MINOR-1) — a withhold that hides what was measured is a worse artefact than the
    flag it replaced."""
    read = []
    for label, key in (
        ("failed_jobs", "failed_jobs"),
        ("incumbent_failed_jobs", "incumbent_failed_jobs"),
        ("advisory_rate_delta", "advisory_rate_delta"),
    ):
        if block.get(key) is not None:
            read.append(f"{label}={_fmt(block[key])}")
    tail = (
        f" The diff WAS read and its values stand in the block ({', '.join(read)})"
        if read
        else " No tier3/diff.json was produced, so there is no reading to record either"
    )
    if flags:
        tail += f"; what it would have flagged: {flags}"
    # ROUND-1 MINOR-A: two marks, because these are two different claims. Without flags the
    # line says "this window pre-registered no tier-3 leg" — a property of the PIN, which is why
    # a deferral may carry it. WITH flags the diff was read and it WOULD have flagged: that is a
    # reading of THIS RUN, and deferring with the flag buried in a carried reason would hide it.
    # The flagged mark deliberately does NOT start with `TIER3_WITHHELD_MARK` (the constant ends
    # in a colon), so `_verdict`'s `startswith` classifies it as an ordinary evidence absence.
    mark = TIER3_WITHHELD_FLAGGED_MARK if flags else TIER3_WITHHELD_MARK
    # ROUND-2 MINOR-H: with flags the diff WAS read, so the "no leg to read them on" clause
    # would contradict the tail that follows it — say what is true in each case.
    leg = (
        "a tier-3 diff was read on this window although it pre-registered no tier-3 leg"
        if flags
        else "this window has no pre-registered tier-3 leg to read them on"
    )
    return (
        f"{mark} [tier3].failed_jobs_max "
        f"{block['failed_jobs_max']:g} and [tier3].advisory_rate_delta_max "
        f"{block['advisory_rate_delta_max']:g} are carried in force (PREREG-e6-w2 §4.6) but "
        f"{leg} — and a bar nobody applied is never a bar that passed (invariant 5).{tail}"
    )


def _task_leg(
    bars: bars_mod.Bars,
    paths_candidate: RunPaths,
    cand_rec: ArmRecord | None,
    stamper: _Stamper,
    files: dict[str, str],
) -> dict[str, Any]:
    """The window-2 claim-plane leg `[B2][F8][N-4]`.

    An extraction candidate is a CLAIM-PLANE candidate: in ingestion phase the resolve
    disambiguator, the contradiction rationale and page synthesis all resolve to
    `[extraction].endpoint` (config.py:470-483). Swapping extraction therefore swaps them, and
    the task suite that measures them runs in window 2. Its absence never blocks a NO-SWAP —
    it blocks a SWAP.
    """
    # `[OPEN-6]`: ABSENT is window 2's rule, not a default to be invented here. The key says "an
    # EXTRACTION candidate is also a claim-plane candidate, so pend its swap until window 2's
    # task leg runs"; in window 2 that leg is THIS window's own, and a window cannot pend on
    # itself. The leg is still read, still bounded, and an unmeasured bound still WITHHOLDS —
    # nothing is passed by dropping the PEND.
    #
    # r1 MINOR-2: the default is fail-OPEN, so it is legal ONLY in the window-2 shape. An
    # INGESTION file that merely FORGOT the key would silently lose the SWAP-PENDING-W2 pend,
    # and a default that loosens a verdict on a typo is the shape this module refuses
    # everywhere else. `bars.load` now refuses a `[verdict]` carrying one of the pair without
    # the other, so "absent" can only ever be the deliberate w2 shape by the time it is read
    # here; this reads the same carrier `_scope_rating` does, so the two cannot drift apart.
    # The default is the WINDOW's own shape: a window with a scope probe is an ingestion window,
    # where the key's absence is an omission and the pend stays ON (the pre-fold behaviour); a
    # window without one is window 2, where absence IS the rule and the pend is off.
    required = bool(
        bars.verdict.get("claim_plane_requires_task_leg", _window_has_scope_probe(bars))
    )
    w2 = RunPaths(root=paths_candidate.root, window=W2_WINDOW, arm=paths_candidate.arm)
    path = w2.arm_dir / "tier2" / "task.json"
    block: dict[str, Any] = {
        "required": required,
        "path": str(path),
        "present": path.exists(),
        "window": W2_WINDOW,
    }
    files[f"candidate:{W2_WINDOW}/tier2/task.json"] = (
        str(path) if path.exists() else f"{path} (absent)"
    )
    if not path.exists():
        return block
    body = _read_json(path)
    if body is None:  # pragma: no cover - exists() was true
        return block
    if stamper.enforce:
        try:
            w2_rec = load_arm(w2)
        except ArmMissing as exc:
            raise ScorecardRefused(
                f"{path} exists but {exc} — a task-leg result with no window-2 arm record is a "
                "number measured against nothing"
            ) from exc
        w2_stamper = _Stamper(
            bars=stamper.bars,
            enforce=True,
            candidate=w2_rec,
            incumbent=stamper.incumbent,
            incumbent_paths=stamper.incumbent_paths,
        )
        w2_stamper.check(body, path, is_incumbent=False)
        block["w2_registered_utc"] = w2_rec.registered_utc
    # `[M3]`: the leg's own verdict on itself, read rather than assumed. `run_task_leg` writes a
    # `suites` map of per-suite bodies; a top-level `ok` exists only on older shapes, so both are
    # read and ANYTHING that is not an unambiguous True leaves the leg unmeasured.
    suites = body.get("suites")
    suite_ok: bool | None = body.get("ok") if isinstance(body.get("ok"), bool) else None
    suite_reasons: list[str] = []
    if isinstance(suites, dict) and suites:
        states = []
        for name, sub in sorted(suites.items()):
            sub = sub if isinstance(sub, dict) else {}
            void = _void_reason(sub)
            if void is not None:
                suite_reasons.append(f"suite {name} is VOID ({void})")
                states.append(False)
                continue
            if sub.get("ok") is not True:
                suite_reasons.append(f"suite {name} reports ok={sub.get('ok')!r}")
                states.append(False)
                continue
            states.append(True)
        suite_ok = all(states) if states else None
    block["ok"] = suite_ok
    block["suite_reasons"] = suite_reasons
    block["voided"] = body.get("voided")

    policy = body.get("language_policy")
    violations: Any = None
    policy_status: str | None = None
    if isinstance(policy, dict):
        policy_status = str(policy.get("status") or "") or None
        if policy_status == "measured" or (policy_status is None and "mismatches" in policy):
            violations = policy.get("mismatches")
        block["language_policy_reason"] = policy.get("reason")
    if violations is None and "language_policy_violations" in body:
        violations = body.get("language_policy_violations")
    block["language_policy_status"] = policy_status
    block["language_policy_violations"] = violations

    reasons: list[str] = []
    if suite_ok is not True:
        reasons.append(
            "the leg's suites are not all ok: " + ("; ".join(suite_reasons) or "no suite reported")
        )
    if _num(violations) is None:
        # The LEG's own reason, verbatim, when it gave one (lane H3 [OPEN-4]: every
        # `not_measured` and every `partial` carries one). A reader of the scorecard must see why
        # THIS run has no reading, not a sentence about what some earlier build could not do.
        leg_reason = block.get("language_policy_reason")
        reasons.append(
            f"language_policy is {policy_status or 'absent'}: "
            + (
                str(leg_reason)
                if leg_reason
                else "the leg reported no reading and no reason for it"
            )
            + ". NOT MEASURED is not a passing check (invariant 5)"
        )
    block["unmeasured_reason"] = "; ".join(reasons)
    block["scored_utc"] = body.get("scored_utc")
    if cand_rec is not None:
        block["arm"] = cand_rec.arm
    return block


def _window_gated_labels(bars: bars_mod.Bars, window: str) -> list[str]:
    """Every bar that GATES in ``window`` — `bars.gated_bars` PLUS this window's own bounds.

    `bars.gated_bars` is WINDOW-BLIND (Fable round 1 MAJOR-1, PREREG-e6-w2 §6j): it drops ANY
    bound carrying a truthy ``window`` key, with no window to compare against, because its two
    original readers — the pin chain and `ceiling_probe` — ask "what must a ceiling probe cover
    in the file's OWN window". Every window-2 bound declares ``window = "w2-retrieval"``, so on
    window 2 it returns ``[]`` whatever ``report_only`` says.

    Reading that as "nothing gates here" made the same bound a gate when it BREACHED (the
    tier-2 reader evaluates it through `_inert_or_foreign_row`, which compares the windows
    properly) and non-existent when it CLEARED — NO-SWAP at 0.70, DEFERRED-TO-OWNER at 0.80.
    So the scorecard reads this instead, at BOTH sites that ask the question: the deferral
    predicate and the Freeze block's `gated_bars` line. `bars.gated_bars` itself is untouched.
    """
    labels = [g.label for g in bars_mod.gated_bars(bars)]
    # ROUND-2 MINOR-G: inert by the ONE definition the tier-2 reader uses (`bars.is_inert`:
    # named AND at its shipped value) — a name over a chosen value is a bar, not an exemption.
    labels.extend(
        f"[tier2].{name}"
        for name, bound in sorted(bars.tier2.items())
        if bound.window == window
        and not bound.report_only
        and not bars_mod.is_inert(bars, f"tier2.{name}")
    )
    return labels


def _verdict(
    bars: bars_mod.Bars,
    *,
    gated: list[str],
    withheld: list[str],
    rating: str,
    regressions: list[RegressionRow],
    tier3_flags: list[str],
    task_block: dict[str, Any],
) -> tuple[str, list[str]]:
    """`[verdict]` applied AS DATA. The order is itself pre-registered (PREREG §6).

    Two window-2 shapes (`[OPEN-6]`/`[OPEN-7]`, session 86 lane H2):

    * ``swap_requires_scope_rating`` ABSENT — the scope probe and its HIGH/MODERATE rating are
      an INGESTION construct, so there is no rating to gate on and none is applied. Absence is
      the rule, read as data, and it is RECORDED in the reasons rather than being silent.
    * ``open7_ruling`` PRESENT AND EMPTY — §7's owner decision has not been taken, so the
      verdict CEILING is `SWAP-PENDING-OWNER`. A ceiling only ever LOWERS: WITHHELD and NO-SWAP
      return before it, so it can convert SWAP and SWAP-WITH-CONDITIONS and nothing else.

    …and since OI-418 a third: an EMPTY `bars.gated_bars()` returns `DEFERRED-TO-OWNER`, ahead
    of every SWAP term and behind every evidence-absence withhold AND every NO-SWAP rule. See
    the two blocks below.
    """
    # OI-418 (a) / owner ruling S88-R4: an EMPTY gated set. `_verdict`'s whole machinery below
    # counts breaches and conditions, and with no gated bar there can be neither — so the
    # fall-through was SWAP, vacuously, on a window where nothing was gated. (Unreachable in
    # practice today only because `[verdict].tier3_withheld = true` is FROZEN into the window-2
    # pair and WITHHELD returns first: a value, not a rule. A value can be re-pinned.)
    #
    # ORDERING, both ends of it.
    #
    # ABOVE the deferral: an evidence absence still returns WITHHELD — a missing leg, an absent
    # value or an unmeasured row is "we could not read this", which is never "the owner rules on
    # it". The ONE exception is the BY-CONSTRUCTION `[verdict].tier3_withheld` line, which says
    # this window pre-registered NO tier-3 leg at all — a property of the pin, not of the run —
    # and it is carried into the deferral's reasons verbatim rather than swallowed. Its sibling
    # line, produced when a diff WAS read and would have flagged, carries a DIFFERENT mark
    # (`TIER3_WITHHELD_FLAGGED_MARK`) and is an evidence absence like any other: a flag buried
    # in a CARRIED reason under a deferral is exactly the masking this rule exists to prevent
    # (round-1 MINOR-A).
    #
    # BELOW it (pre-execution review MINOR-5): the deferral is taken only after every NO-SWAP
    # rule has had its say, and it is placed physically below them. `bars.gated_bars` EXCLUDES
    # the `[tier3]` flag bars on a schema-1 file, so an empty gated set does NOT mean "no rule
    # can fire": a schema-1 window whose `tier3_withheld` is absent or false, with a diff
    # carrying a flag, must still return NO-SWAP under `tier3_flag_blocks_swap`. Deferring
    # ahead of that would mask a real regression behind "nothing was gated". The same reasoning
    # covers the scope-rating gate; the breach/condition branches are vacuous on an empty gated
    # set but cost nothing to leave above.
    by_construction = [r for r in withheld if r.startswith(TIER3_WITHHELD_MARK)]
    evidence_absences = [r for r in withheld if not r.startswith(TIER3_WITHHELD_MARK)]
    # The BELT (round-1 review): whatever the label list says, a row carrying `ok` / `breach` /
    # `condition` is a bound that was EVALUATED and can bear a verdict, so this window cannot be
    # "nothing gates here". It is deliberately independent of `gated` — one is a reading of the
    # bars, the other a reading of what the run actually scored, and a deferral needs both.
    evaluated = [r for r in regressions if r.status in ("ok", "breach", "condition")]
    deferrable = not gated and not evidence_absences and not evaluated
    if withheld and not deferrable:
        return WITHHELD, [f"WITHHELD: {r}" for r in withheld]
    reasons: list[str] = []
    breaches = [r for r in regressions if r.status == "breach"]
    conditions = [r for r in regressions if r.status == "condition"]
    max_conditions = int(bars.verdict_value("swap_with_conditions_max_breached_tier2"))
    required_rating = bars.verdict.get("swap_requires_scope_rating")

    if bool(bars.verdict_value("tier3_flag_blocks_swap")) and tier3_flags:
        return NO_SWAP, [f"tier-3 flag blocks a swap: {f}" for f in tier3_flags]
    if required_rating is not None and rating != str(required_rating):
        return NO_SWAP, [
            f"scope rating is {rating}, the bars require {required_rating} for a swap "
            "(design §1.4: HIGH means 'worth a full validator run', never 'swap')"
        ]
    if breaches:
        return NO_SWAP, [
            f"tier-2 bound {r.name} breached BEYOND its tolerance ({r.comparison}; "
            f"{r.margin:.6g} past the bound, tolerance {r.tolerance:g})"
            for r in breaches
            if r.margin is not None
        ] or [f"tier-2 bound {r.name} breached" for r in breaches]
    if len(conditions) > max_conditions:
        return NO_SWAP, [
            f"{len(conditions)} tier-2 bounds breached within tolerance; the bars allow "
            f"at most {max_conditions}"
        ] + [f"  - {r.name}: {r.comparison}" for r in conditions]

    # OI-418 (a), placed HERE by the pre-execution review: every NO-SWAP rule above has had its
    # say, so a deferral can no longer mask one. What remains below is the SWAP family, and a
    # SWAP off an empty gated set is a verdict on nothing.
    if deferrable:
        return DEFERRED_TO_OWNER, _deferred_reasons(bars, regressions, by_construction)

    if conditions:
        verdict = SWAP_WITH_CONDITIONS
        reasons = [
            f"tier-2 bound {r.name} breached within its tolerance ({r.comparison}) — the "
            "condition the owner is being asked to accept"
            for r in conditions
        ]
    else:
        verdict = SWAP
        reasons = [
            (f"scope {rating}, " if required_rating is not None else "")
            + "every tier-2 bound inside its bound, no tier-3 flag",
        ]
    if required_rating is None:
        reasons.append(
            "no scope-rating gate in this window: [verdict].swap_requires_scope_rating is "
            "absent, which is the pre-registered rule and not an oversight — the scope probe's "
            "HIGH/MODERATE rating is an ingestion construct with nothing to read here"
        )
    ceiling = _open7_ceiling(bars)
    if task_block.get("required") and not task_block.get("present"):
        # SWAP-PENDING-W2 is already a pend, so the §7 ceiling has nothing to lower; its reason
        # is still printed, because "and the owner's §7 decision is also outstanding" is
        # information the reader needs either way.
        return SWAP_PENDING_W2, reasons + ([ceiling] if ceiling else []) + [
            "the window-2 claim-plane task leg has not run: an extraction candidate is also a "
            "claim-plane candidate (design §2.4/§2.6, owner ask 1), so the swap recommendation "
            f"is PENDING until {task_block.get('path')} exists"
        ]
    # M8: there is deliberately no `task_block["voided"]` branch. Nothing ever wrote that key —
    # `run_task_leg` stamps `voided` on each SUITE body inside `suites`, not on task.json — so
    # the branch could not fire, and its existence read as coverage that did not exist. A voided
    # task suite is handled INSIDE the task block itself: `_task_block` runs `_void_reason` over
    # each suite body, a void suite lands in `suite_reasons` and drives `ok` to not-True, which
    # leaves `task_language_policy_violations` unmeasured — and an unmeasured bound WITHHOLDS.
    if ceiling:
        return SWAP_PENDING_OWNER, reasons + [ceiling]
    if OPEN7_RULING_KEY in bars.verdict:
        # Only window 2 carries the key, and by here the verdict is SWAP or
        # SWAP-WITH-CONDITIONS — every other path has returned. So this prints on a SWAP
        # VERDICT and only on one (owner ruling R5, session 87).
        reasons = reasons + [OPEN7_SWAP_CONSEQUENCE]
    return verdict, reasons


def _deferred_reasons(
    bars: bars_mod.Bars, regressions: list[RegressionRow], by_construction: list[str]
) -> list[str]:
    """The reasons `DEFERRED-TO-OWNER` carries (OI-418 (a)).

    A deferral is only honest if the reader can see WHAT is being deferred, so the rows the
    owner actually rules on — the report-only ones — are listed here WITH BOTH ARMS' numbers,
    and a row that carries no reading is said to carry none rather than printing an em dash the
    reader has to interpret.

    Everything the swap paths below would have printed about this window's SHAPE is printed
    here too — the §7 ceiling and the absent scope-rating gate — because a deferral that
    silently drops them would be a render with LESS in it than the vacuous SWAP it replaced.
    """
    reasons = [
        "DEFERRED TO OWNER: NO BAR GATES IN THIS WINDOW — the gated set is EMPTY: every "
        "[tier2] bound here is report-only, declared for another window, or left at a value "
        "nothing can breach, so there is no bound whose "
        "breach or clearance a swap recommendation could rest on, and no SWAP / "
        "SWAP-WITH-CONDITIONS / NO-SWAP is rendered on an empty gated set (that would be a "
        "verdict on nothing).",
        "Owner ruling S88-R4 (2026-09-14, session 88) made this window's one gated bar "
        "REPORT-ONLY; the swap ruling is the owner's act 15, taken on the paired report-only "
        "readings below. The validator never flips anything (design §2.6).",
    ]
    # `report` is the demoted row; `deferred-w2` is the window-2 task bound whose leg did not
    # run. BOTH are readings the owner is asked to rule on, and listing only the first dropped
    # the one row S88-R4 actually names out of the deferral (round-1 MAJOR-2).
    reported = [r for r in regressions if r.status in ("report", "deferred-w2")]
    if reported:
        reasons.append("the report-only readings the owner rules on:")
        for r in reported:
            # MINOR-B: the old text said "NO READING was taken for either arm", which is a claim
            # about the LEG. For `surge_placeholder` it is false — that leg RAN (992/992 on the
            # session-88 incumbent); what is missing is a READER in this scorecard. Say what is
            # true and point at the column that says why.
            missing = [
                who
                for who, value in (("candidate", r.candidate), ("incumbent", r.incumbent))
                if value is None
            ]
            note = (
                f" — this scorecard carries no {' or '.join(m.upper() for m in missing)} "
                "reading for this row (see its comparison column)"
                if missing
                else ""
            )
            reasons.append(
                f"  - {r.name}: candidate {_fmt(r.candidate)}, incumbent {_fmt(r.incumbent)}{note}"
            )
        unread = [r.name for r in reported if r.candidate is None or r.incumbent is None]
        if unread:
            reasons.append(
                f"⚠ {len(unread)} of the rows above are missing at least one arm's reading "
                f"({', '.join(unread)}) — a report-only row never withholds (owner ruling R8), "
                "so the deferral renders; the owner is ruling WITHOUT those numbers"
            )
    else:
        reasons.append(
            "⚠ no report-only row was rendered at all: the deferral has nothing to defer ON, "
            "which is a defect in the bars or in the legs, not a reading"
        )
    reasons.extend(
        f"CARRIED (by construction, not an evidence absence): {r}" for r in by_construction
    )
    if bars.verdict.get("swap_requires_scope_rating") is None:
        reasons.append(
            "no scope-rating gate in this window: [verdict].swap_requires_scope_rating is "
            "absent, which is the pre-registered rule and not an oversight — the scope probe's "
            "HIGH/MODERATE rating is an ingestion construct with nothing to read here"
        )
    ceiling = _open7_ceiling(bars)
    if ceiling:
        reasons.append(ceiling)
    return reasons


def _open7_ceiling(bars: bars_mod.Bars) -> str:
    """PREREG-e6-w2 §7's ceiling reason, or ``""`` when it does not apply.

    PRESENT-AND-EMPTY is "the decision is owed and has not been taken"; ABSENT is "this window
    never had a §7 decision to take" (w1, w1b). Only the first caps the verdict — defaulting an
    absent key to the ceiling would pend the two frozen ingestion windows on a decision that is
    not theirs, and defaulting an empty one to "ruled" would be the ceiling quietly not existing.
    """
    if OPEN7_RULING_KEY not in bars.verdict:
        return ""
    ruling = str(bars.verdict.get(OPEN7_RULING_KEY) or "").strip()
    if ruling:
        return ""
    return (
        f"VERDICT CEILING {SWAP_PENDING_OWNER}: [verdict].{OPEN7_RULING_KEY} is empty — "
        "PREREG-e6-w2 §7's owner decision (accept the weights divergence / refuse it / "
        "re-scope) has not been taken. D-IMPL-243 #1 pinned ONE weights identity, and a "
        "generation swap makes the claim plane run on different weights in `ingestion` phase "
        "than in `retrieval` phase. That is not a defect this scorecard can rule on, so the "
        "recommendation above is the best reading available and NOT a swap"
    )


# --------------------------------------------------------------------------------- render


def _table(headers: list[str], rows: list[list[str]]) -> list[str]:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    out.extend("| " + " | ".join(r) + " |" for r in rows)
    return out


def render_markdown(sc: Scorecard) -> str:
    """The owner-facing artefact. The verdict is FIRST and its reasons are with it."""
    L: list[str] = []
    L.append(f"# E6 validator scorecard — {sc.window}/{sc.arm} vs {sc.against}")
    L.append("")
    L.append(f"**VERDICT: {sc.verdict}**")
    L.append("")
    for reason in sc.verdict_reasons:
        L.append(f"- {reason}")
    if not sc.verdict_reasons:
        L.append("- (no reasons recorded)")
    L.append("")
    L.append(
        "The validator never flips anything (design §2.6): this is an input to the owner's "
        "decision, not a decision."
    )
    L.append("")
    L.append(f"Generated {sc.generated_utc} · run root `{sc.run_root}`")
    L.append("")

    L.append("## Freeze")
    L.append("")
    L.extend(
        _table(
            ["field", "value"],
            [[k, f"`{_fmt(v)}`"] for k, v in sc.freeze.items() if k != "pin_refusals_skipped"],
        )
    )
    L.append("")
    # A pin-chain refusal this window did not have to answer is RECORDED here, in prose, beside
    # the `[meta]` block it belongs to (session 88, lane T4 / OI-416 family). Guarded on the KEY
    # — which only a window that skipped something carries — so the two FROZEN renders emit
    # nothing new.
    skipped = sc.freeze.get("pin_refusals_skipped") or []
    if skipped:
        L.append("pin refusals skipped: this window was not asked for —")
        for why in skipped:
            L.append(f"- {why}")
        L.append("")

    L.append("## Arms")
    L.append("")
    for label, block in sc.arms.items():
        L.append(f"### {label} — `{block.get('arm')}` ({block.get('window')})")
        L.append("")
        L.append(f"- aliases: `{_fmt(block.get('aliases'))}`")
        L.append(f"- placement: `{_fmt(block.get('placement'))}`")
        L.append(
            f"- registered: `{_fmt(block.get('registered_utc'))}` at commit `{_fmt(block.get('commit'))}`"
        )
        L.append(
            f"- engine identity: `{json.dumps(block.get('identity'), sort_keys=True, ensure_ascii=False)}`"
        )
        L.append(f"- tier 0 disqualified: `{_fmt(block.get('tier0_disqualified'))}`")
        L.append(
            f"- tier 0 identity == arm record: `{_fmt(block.get('tier0_identity_matches_arm_record'))}`"
        )
        # `[OPEN-10]` (lane T2): guarded on the KEY, which only a window-2-FORM tier 0 produces,
        # and on `FROZEN_RENDER_WINDOWS` for the same reason the soak line is — a re-render of
        # w1/w1b must emit nothing new.
        if (
            "tier0_pin_matches_arm_record" in block
            and block.get("window") not in FROZEN_RENDER_WINDOWS
        ):
            L.append(
                "- tier 0 serving pin == arm record: "
                f"`{_fmt(block.get('tier0_pin_matches_arm_record'))}`"
            )
        # MINOR-3: the markdown had NO soak line at all, so a WAIVED arm and a SOAKED one read
        # identically in the document humans actually open. Guarded on the KEY, which only a
        # schema-2 / non-legacy arm block carries (`_arm_block`, `[Y4]`) — a w1 re-render emits
        # nothing new. The soaked shape prints the keys `_soak_block` actually carries: `minutes`
        # is the WALL clock (the held span, `minutes_under_load`, is not among its seven keys;
        # `arm-register`'s exit-7 door is what gated the held one), so the line says "wall".
        if "soak" in block and block.get("window") not in FROZEN_RENDER_WINDOWS:
            soak_block = block.get("soak")
            if isinstance(soak_block, dict) and "waived" in soak_block:
                w = soak_block["waived"] or {}
                L.append(
                    f"- soak: WAIVED by owner ruling `{_fmt(w.get('ruling'))}` "
                    f"(`{_fmt(w.get('source'))}`)"
                )
            elif isinstance(soak_block, dict):
                L.append(
                    f"- soak: held `{_fmt(soak_block.get('minutes'))}` min (wall), "
                    f"down=`{_fmt(soak_block.get('dispatch_engine_down_count'))}`"
                )
            else:
                L.append(f"- soak: MISSING (`{SOAK_REL}` absent)")
        L.append(
            f"- attestation: `{json.dumps(block.get('attestation'), sort_keys=True, ensure_ascii=False)}`"
        )
        L.append("")

    L.append(f"## Scope probe (OI-144) — rating {sc.scope.get('rating')}")
    L.append("")
    L.append(f"Trust label: *{sc.scope.get('trust_label', TRUST_SCOPE)}*")
    L.append("")
    L.extend(
        _table(
            ["term", "value"],
            [
                [k, f"`{_fmt(v)}`"]
                for k, v in sc.scope.items()
                if k not in ("reasons", "trust_label")
            ],
        )
    )
    L.append("")
    for reason in sc.scope.get("reasons") or []:
        L.append(f"- {reason}")
    if sc.scope.get("reasons"):
        L.append("")

    L.append("## Benefits (Tier 1)")
    L.append("")
    L.extend(
        _table(
            [
                "arm",
                "metric",
                "candidate",
                "incumbent",
                "improvement",
                "floor",
                "meets floor",
                "trust",
                "note",
            ],
            [
                [
                    r.name,
                    r.metric,
                    _fmt(r.candidate),
                    _fmt(r.incumbent),
                    _fmt(r.improvement),
                    _fmt(r.floor),
                    _fmt(r.meets_floor),
                    r.trust_label,
                    r.note,
                ]
                for r in sc.benefits
            ],
        )
    )
    L.append("")
    L.append("### Collapse delta (no bar — a delta report)")
    L.append("")
    L.extend(_table(["field", "value"], [[k, f"`{_fmt(v)}`"] for k, v in sc.collapse.items()]))
    L.append("")

    L.append("## Regressions (Tier 2)")
    L.append("")
    if not sc.freeze.get("bars_pinned"):
        L.append(
            "> ⚠ The bars are NOT pinned: every bound below was compared against a PLACEHOLDER "
            "value, so an OK or a BREACH here means nothing. The statuses become readable only "
            "after the D-IMPL-183 pre-execution review sets the numbers."
        )
        L.append("")
    L.extend(
        _table(
            [
                "bound",
                "kind",
                "bound value",
                "tolerance",
                "candidate",
                "incumbent",
                "status",
                "comparison",
                "trust",
                "note",
            ],
            [
                [
                    r.name,
                    r.kind,
                    _fmt(r.bound),
                    _fmt(r.tolerance),
                    _fmt(r.candidate),
                    _fmt(r.incumbent),
                    r.status.upper(),
                    r.comparison,
                    r.trust_label,
                    r.note,
                ]
                for r in sc.regressions
            ],
        )
    )
    L.append("")

    L.append("## Tier 3 (integration mini-ingest)")
    L.append("")
    L.extend(_table(["field", "value"], [[k, f"`{_fmt(v)}`"] for k, v in sc.tier3.items()]))
    L.append("")

    L.append("## Claim-plane task leg (window 2)")
    L.append("")
    L.extend(_table(["field", "value"], [[k, f"`{_fmt(v)}`"] for k, v in sc.task_leg.items()]))
    L.append("")

    if sc.flags:
        L.append("## Flags")
        L.append("")
        L.extend(f"- {f}" for f in sc.flags)
        L.append("")
    if sc.withheld_reasons:
        # OI-418: on a DEFERRED render the same list is present (the by-construction tier-3
        # line stands in it) but the verdict is not withheld, and a heading that says it is
        # would contradict the VERDICT line four screens above. Every other verdict keeps the
        # heading it has always had, so the two FROZEN renders emit nothing new.
        L.append(
            "## Withheld readings (the verdict is DEFERRED, not withheld)"
            if sc.verdict == DEFERRED_TO_OWNER
            else "## Why the verdict is withheld"
        )
        L.append("")
        L.extend(f"- {r}" for r in sc.withheld_reasons)
        L.append("")
    L.append("## Load notes and honesty rules")
    L.append("")
    for note in sc.load_notes:
        L.append(f"- {note}")
    for note in sc.notes:
        L.append(f"- {note}")
    L.append(
        f"- directional families (n < the pre-registered cell size): "
        f"`{json.dumps(sc.directional_families, ensure_ascii=False)}`"
    )
    L.append("")
    L.append("## Files read")
    L.append("")
    L.extend(_table(["key", "path"], [[k, f"`{v}`"] for k, v in sorted(sc.files_read.items())]))
    L.append("")
    return "\n".join(L)


# ------------------------------------------------------------------------------------ CLI


def register(sub: Any) -> None:
    p = sub.add_parser(
        "scorecard",
        help="render the E6 scorecard for one arm against the incumbent baseline",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--run-root", required=True, help="the …/e6 run directory")
    p.add_argument("--window", default=DEFAULT_WINDOW, choices=list(WINDOWS))
    p.add_argument("--arm", required=True, help="the candidate arm")
    p.add_argument("--against", default=INCUMBENT, help="the baseline arm (default: incumbent)")
    # `[B1]`: no computed default here — an argparse default is evaluated when the parser is
    # built, before `--window` is read, so a per-window default is impossible at this point and a
    # frozen one would silently render a 1b run against window 1's pinned files. `_cmd_scorecard`
    # resolves both from the window instead.
    p.add_argument("--bars", default=None, help="default: this --window's canonical bars file")
    p.add_argument("--overlay", default=None, help="default: this --window's canonical overlay")
    # m14: there is deliberately NO `--repo-root` flag. The `repo_root` KWARG exists for the
    # test fixture, but as a CLI option it was a way around the freeze in operator's clothing:
    # every rule the anchor rests on — the tag, the post-tag log, the dirty check, the
    # `pinned_commit` ancestry — is asked of that directory, so pointing it at a clean throwaway
    # checkout made all four pass while THIS tree's bars were edited.
    p.set_defaults(func=_cmd_scorecard)


def bars_default(window: str = DEFAULT_WINDOW) -> Path:
    return bars_mod.canonical_bars(window, REPO_ROOT)


def overlay_default(window: str = DEFAULT_WINDOW) -> Path:
    return bars_mod.canonical_overlay(window, REPO_ROOT)


def _cmd_scorecard(args: argparse.Namespace) -> int:
    root = Path(args.run_root)
    cand = RunPaths(root=root, window=args.window, arm=args.arm)
    inc = RunPaths(root=root, window=args.window, arm=args.against)
    try:
        sc = build(
            cand,
            inc,
            Path(args.bars) if args.bars else bars_default(args.window),
            Path(args.overlay) if args.overlay else overlay_default(args.window),
            # m14: read the module global at CALL time rather than relying on `build`'s
            # def-time default, so the CLI has exactly one repo root and a test can point the
            # whole entry point at a fixture checkout without a flag existing for an operator.
            repo_root=REPO_ROOT,
        )
    except ScorecardRefused as exc:
        print(f"scorecard: REFUSED — {exc}", file=sys.stderr)
        return EXIT_REFUSED
    md = render_markdown(sc)
    out_md = cand.arm_dir / "scorecard.md"
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(md + "\n" if not md.endswith("\n") else md, encoding="utf-8")
    write_json(cand.arm_dir / "scorecard.json", sc.to_json())
    print(md)
    print(f"\nwrote {out_md} and {cand.arm_dir / 'scorecard.json'}")
    return 0
