"""Eval reports, gate evaluation, and the strata_gates writer (Wave 1, Task 3).

Gates are evaluated from ``km.toml [gates]`` thresholds (Design §9 + addendum
M7). Extraction ``f1``/``modality_accuracy`` gates are **per-stratum** (one
:class:`GateResult` per stratum — FR-E2 degradation is per-stratum by
definition; suite-level aggregates stay informative metrics). A stratum that
omitted ``modality_accuracy`` (zero matched claims; ``details["matched"] = 0``
records why) has that gate skipped. Resolution/contradiction gates are
suite-level; retrieval/task/OCR report metrics only in Wave 1 (thresholds are
pinned in Waves 2/3b).

:func:`write_strata_gates` implements addendum M20: it writes ``km.strata_gates`` rows and
**raises :class:`StubGateError` when the extraction suite's adapter is not ``kind == "live"``**
— stub numbers must never poison FR-E2 degradation. Since OI-686 K5 (lane s143-k5write) a live
extraction suite writes ONLY the r3 governing f1 rows (:mod:`km.evalx.t1_governing`); its
exact-scorer GateResults stay in the report and are never upserted.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy import Engine
from sqlalchemy.engine import Connection

from km.claims.spot_check import write_gate_rows
from km.claims.strata_trust import Trust
from km.evalx.goldset import AdapterInfo, SuiteManifest
from km.evalx.scoring import SuiteScores
from km.evalx.t1_governing import T1GoverningReading, T1GoverningRefused, governing_rows

__all__ = [
    "CandidateCountError",
    "EvalReport",
    "GateResult",
    "StubGateError",
    "SuiteReport",
    "apply_report_only",
    "evaluate_gates",
    "known_gate_names",
    "write_report",
    "write_strata_gates",
]


class StubGateError(RuntimeError):
    """Raised when strata_gates rows would be written from a non-live adapter."""


class CandidateCountError(RuntimeError):
    """Retrieval invariant #8 violated: a required dense arm returned the wrong
    candidate count. Raised by the retrieval scorer after all queries are
    scored, carrying the per-query detail in ``args``.

    The scorer attaches the fully computed :class:`SuiteScores` as ``scores``
    (G8: the violation must not discard the run's numbers) and the runner
    attaches the assembled :class:`SuiteReport` as ``suite_report`` so the
    full EvalReport is still written before the error propagates to the CLI.
    """

    def __init__(self, *args: object, scores: SuiteScores | None = None) -> None:
        super().__init__(*args)
        self.scores = scores
        self.suite_report: SuiteReport | None = None


class GateResult(BaseModel):
    """One evaluated gate: threshold vs measured, suite-level or per-stratum."""

    gate: str  # e.g. "extraction_f1_min" (the km.toml [gates] key)
    metric: str
    threshold: float
    measured: float
    passing: bool
    stratum: dict[str, str] | None = None  # None = suite-level
    #: OI-386 — this bar is REPORT-ONLY: the number stands, the VERDICT does not.
    #: ``passing`` is still computed (a report-only bar is not a lie) but the CLI
    #: prints no PASS/FAIL word for it and nobody may quote one. Declared by name in
    #: km.toml's ``[eval].report_only_gates``. The default keeps every previously
    #: written report deserialisable and every existing bar a gate.
    report_only: bool = False


class GateSkip(BaseModel):
    """A gate that could NOT be evaluated, surfaced EXPLICITLY.

    OI-87's bug is green-by-omission: a gate whose data source is not present (no second run
    for tau_stability, no batch-1 reference for recall@saturation, no gold claims in a stratum
    for value-F1 — OI-89) simply vanishes from the report and "the suite passes". A ``GateSkip``
    is the anti-omission: the wiring emits one per un-runnable gate so the report body carries an
    explicit ``SKIPPED (unmeasured: <reason>)`` line, never a silent pass. ``stratum`` is
    ``None`` for a suite-level gate. This is a REPORT record, not a gate outcome — it is kept out
    of ``SuiteReport.gates`` (and thus out of the FR-E2 ``strata_gates`` writer).

    OI-341 R3 moved it here from :mod:`km.evalx.saturation` (which re-exports it) and gave
    every suite report a ``skips`` list: the §G.10 collapse needed exactly this shape for the
    RETRIEVAL and TASK suites, where an absent gold rendered as ``measured = 0.0000 … FAIL``
    — a number indistinguishable from "the stack retrieved nothing".
    """

    gate: str
    reason: str
    stratum: dict[str, str] | None = None


class SuiteReport(BaseModel):
    suite: str
    gold_manifest: SuiteManifest  # ties scores to the gold version (M28)
    adapter: AdapterInfo
    scores: SuiteScores
    gates: list[GateResult]
    #: OI-341 R3 — gates NOT evaluated, each with its reason. Never a 0.0 stand-in.
    skips: list[GateSkip] = []
    #: OI-341 R5 — the manifest-membership pre-flight, run BEFORE the adapter exists,
    #: against ``[intake].manifest_path`` (not the gold's own corpus_root, which is the
    #: thing under suspicion). ``None`` for suites/paths where it does not apply.
    gold_membership: dict | None = None
    #: OI-341 R7 — this suite's quality gates were SKIPPED because the gold is not about
    #: this corpus. An absence, not a score; the CLI turns it into exit code 3.
    unmeasured: bool = False
    #: OI-428 (session 106, Fable r1 fold 3) — the per-item prediction width this suite ACTUALLY
    #: ran at: ``{"width", "why", "mode"}`` (``mode`` = the dispatcher mode (km.toml parse — this
    #: process's ``load_dispatch``, never a live ``/status`` call), ``None`` when no dispatcher
    #: view was read). Serving concurrency moves batch composition (OI-69), so it is a
    #: fact about the measurement and belongs in the JSON, not only on stderr. ``None`` = a report
    #: written by code that recorded nothing.
    fanout: dict | None = None
    #: OI-686 K5 (lane s143-k5write, D-579) — the r3 reading of a LIVE extraction suite, computed only when the run
    #: writes gates (:mod:`km.evalx.t1_governing`). It carries the numbers, never the stamp: the evidence key is minted
    #: by ``governing_rows`` at write time. ``None`` = not computed; a live extraction write then REFUSES.
    t1_governing: T1GoverningReading | None = None


class EvalReport(BaseModel):
    run_id: str  # uuid4
    created_at: str  # ISO timestamp
    harness_version: str  # "km-eval/<package version>"
    config_hash: str  # sha256 of canonical JSON of km.toml [gates]+[eval]
    #: OI-386 — the pre-registration this run was pinned to, stamped beside the config
    #: hash. ``None`` = the run named none, which is itself a readable fact: nothing in
    #: such a run is pre-registered.
    prereg_path: str | None = None
    prereg_sha256: str | None = None
    #: The ANNOTATED TAG the pre-registration pins itself to (the E6 convention). A commit
    #: sha cannot work here: a file cannot contain the sha of the commit that contains it.
    prereg_pinned_tag: str | None = None
    #: False = ``--prereg-unverified``: the document is NAMED but git vouched for nothing.
    #: In the HEADER, not on stderr, so a reader of the JSON alone can tell the two apart.
    prereg_verified: bool | None = None
    #: Session 102 (W8-4 step 5 row 2, the B3 arm seam) — the extractor prompt ARM this run
    #: measured, when it was not the deployed ``prompts/extractor/v1.md``. ``None`` = the
    #: deployed prompt, which is itself the readable fact. ``sha256`` is the RENDERED system
    #: message (comparable to ``km.claims.prompt.EXTRACTOR_PROMPT_SHA256``);
    #: ``file_sha256`` is the file's own bytes, so a pre-registration's frozen-input sha is
    #: re-assertable against the file that actually ran.
    extractor_prompt_path: str | None = None
    extractor_prompt_id: str | None = None
    extractor_prompt_sha256: str | None = None
    extractor_prompt_file_sha256: str | None = None
    #: OI-487 W12 (session 108): the claim-STAGING revision (``km.claims.extract.STAGING_REV``) the
    #: run's extraction code carried. The W12 fix changed what staging admits without an
    #: ``EXTRACTOR_VERSION`` bump (controller ruling), so this is what tells a pre-fix report from a
    #: post-fix one. ``None`` = a report written before the key existed.
    extract_staging_rev: str | None = None
    #: Session 115 lane L-PF (Fable plan r1 MINOR 2): which rerank pool production SHIPPED when this run was taken
    #: (``[retrieval.redesign] pool_mode`` of the km.toml the run read) and that km.toml's sha256 — after the R-POOL flip a
    #: pre-flip and a post-flip live run must be distinguishable from the JSON alone. ``None`` = written before the keys.
    shipped_pool_mode: str | None = None
    km_toml_path: str | None = None
    km_toml_sha256: str | None = None
    suites: list[SuiteReport]
    #: OI-341 R7 — ``--allow-unmeasured`` was passed: exit 3 is downgraded to 0 and the
    #: run is stamped as knowingly unmeasured (the legitimate case of running a pack
    #: against a corpus it only partly covers).
    unmeasured_allowed: bool = False


# ---------------------------------------------------------------------------
# gate evaluation
# ---------------------------------------------------------------------------

#: Gate direction: True = higher-is-better (measured >= threshold passes),
#: False = lower-is-better (measured <= threshold passes).
_HIGHER_IS_BETTER = True
_LOWER_IS_BETTER = False

#: Per-stratum gates by suite: (gates-config key, metric name, direction).
_STRATUM_GATES: dict[str, list[tuple[str, str, bool]]] = {
    "extraction": [
        ("extraction_f1_min", "f1", _HIGHER_IS_BETTER),
        ("modality_accuracy_min", "modality_accuracy", _HIGHER_IS_BETTER),
    ],
    # Wave 3b (OI-3 item 2): per-pair recall@k floor, pinned from the Task-12
    # tuning run; provisional-on-synthetic, re-validated Wave 6b.
    "retrieval": [
        ("retrieval_recall_min", "recall_at_k", _HIGHER_IS_BETTER),
    ],
}

#: Suite-level gates by suite. OCR has none (bake-off reports only; Wave 2).
_SUITE_GATES: dict[str, list[tuple[str, str, bool]]] = {
    "extraction": [("link_precision_min", "link_precision", _HIGHER_IS_BETTER)],
    "resolution": [
        ("false_merge_max", "false_merge_rate", _LOWER_IS_BETTER),
        ("false_split_max", "false_split_rate", _LOWER_IS_BETTER),
    ],
    "contradiction": [("contradiction_type_accuracy_min", "per_type_accuracy", _HIGHER_IS_BETTER)],
    # Wave 3b (OI-3 item 2): suite-level floors; provisional-on-synthetic.
    # OI-341 R4: the membership bars get their OWN gate names, so a collapse is no longer
    # spelled as "recall 0.0000". They are the only two bars the OI-341 leg gates on
    # (owner ruling, session 81) — pure set arithmetic / verify-at-offsets, floor 0,
    # ceiling 1, and they separate a mismatched pack from a matched one perfectly.
    "retrieval": [
        ("retrieval_recall_suite_min", "recall_at_k", _HIGHER_IS_BETTER),
        ("retrieval_gold_membership_min", "gold_located_fraction", _HIGHER_IS_BETTER),
    ],
    "task": [
        ("task_fact_score_min", "fact_score", _HIGHER_IS_BETTER),
        ("task_provenance_min", "provenance_score", _HIGHER_IS_BETTER),
        ("task_gold_membership_min", "task_membership_fraction", _HIGHER_IS_BETTER),
    ],
}


#: Gate names built directly by the runner's live-adapter guards rather than declared in
#: ``_STRATUM_GATES`` / ``_SUITE_GATES``. Listed here so a report-only DECLARATION naming one
#: is recognised as a real bar (see :func:`known_gate_names`).
_GUARD_GATE_NAMES = (
    "retrieval_gold_membership_min",
    "task_gold_membership_min",
    "task_provenance_verified",
)


#: The Part-A saturation gates (``km.evalx.saturation``). They ride the extraction report's
#: ``saturation_gates`` field — never ``km.strata_gates`` — and their km.toml bars are all
#: PROVISIONAL. Listed here so a report-only declaration naming one is recognised (OI-487 lane Q2,
#: gate audit A8: until then declaring ``value_f1_min`` report-only was REFUSED as unknown).
SATURATION_GATE_NAMES = (
    "recall_saturation_min",
    "tau_stability",
    "value_f1_min",
    "corroborated_precision_min",
    "saturation_health_max_unsaturated_frac",
    "citation_fail_rate_rollup",
)


def known_gate_names() -> frozenset[str]:
    """Every gate name this harness can produce, across all suites.

    The vocabulary a report-only declaration is checked against (Fable r1 finding 7). It is
    STATIC on purpose: checking against the bars a particular run produced would refuse a
    legal declaration whenever the run covers fewer suites than km.toml describes, while a
    typo — the thing the check exists to catch — is caught either way.
    """
    names: set[str] = set(_GUARD_GATE_NAMES) | set(SATURATION_GATE_NAMES)
    for table in (_STRATUM_GATES, _SUITE_GATES):
        for rows in table.values():
            names.update(gate for gate, _metric, _direction in rows)
    return frozenset(names)


def _base_gate_name(gate: str) -> str:
    """The declarable name of a gate, without a rendered parenthetical suffix.

    ``membership_gate`` names its default-floor bar
    ``"<gate> (default floor — not configured in [gates])"``; a report-only
    declaration names the BAR, not that rendering.
    """
    return gate.split(" (", 1)[0].strip()


def apply_report_only(
    gates: list[GateResult], report_only: Collection[str] | None
) -> list[GateResult]:
    """Mark every gate whose name is declared report-only (OI-386).

    Applied to the guard/membership gates too — they are constructed directly rather
    than through :func:`evaluate_gates`, and a bar that is report-only in one place and
    a verdict in another is exactly the confusion the flag exists to end.
    """
    names = {_base_gate_name(n) for n in (report_only or ())}
    if not names:
        return gates
    return [
        g.model_copy(update={"report_only": True}) if _base_gate_name(g.gate) in names else g
        for g in gates
    ]


def _evaluate_one(
    gate: str,
    metric: str,
    higher_is_better: bool,
    metrics: dict[str, float],
    gates_cfg: dict,
    stratum: dict[str, str] | None,
) -> GateResult | None:
    """Evaluate one gate; None when the threshold is unconfigured or the metric
    is absent (a stratum with zero matched claims omits ``modality_accuracy``;
    a zero-denominator resolution stratum omits its rate — gate skipped, the
    reason recorded in the scorer's ``details``)."""
    if gate not in gates_cfg or metric not in metrics:
        return None
    threshold = float(gates_cfg[gate])
    measured = float(metrics[metric])
    passing = measured >= threshold if higher_is_better else measured <= threshold
    return GateResult(
        gate=gate,
        metric=metric,
        threshold=threshold,
        measured=measured,
        passing=passing,
        stratum=stratum,
    )


def evaluate_gates(
    scores: SuiteScores, gates_cfg: dict, *, report_only: Collection[str] | None = None
) -> list[GateResult]:
    """Evaluate the standing gates for one suite's scores.

    ``gates_cfg`` is the ``km.toml [gates]`` table. Per-stratum gates come
    first (in strata order), then suite-level gates. Suites without configured
    gates (retrieval/task/ocr in Wave 1) yield an empty list.

    ``report_only`` (OI-386) is the set of gate names declared report-only for this
    run — ``km.toml [eval].report_only_gates``. It changes no measurement and no
    threshold: it marks the results so the CLI prints no verdict for them.
    """
    results: list[GateResult] = []
    for stratum_result in scores.strata:
        for gate, metric, direction in _STRATUM_GATES.get(scores.suite, []):
            evaluated = _evaluate_one(
                gate, metric, direction, stratum_result.metrics, gates_cfg, stratum_result.stratum
            )
            if evaluated is not None:
                results.append(evaluated)
    for gate, metric, direction in _SUITE_GATES.get(scores.suite, []):
        evaluated = _evaluate_one(gate, metric, direction, scores.metrics, gates_cfg, None)
        if evaluated is not None:
            results.append(evaluated)
    return apply_report_only(results, report_only)


# ---------------------------------------------------------------------------
# report writing
# ---------------------------------------------------------------------------


def write_report(report: EvalReport, out_dir: Path) -> Path:
    """Write the scored-JSON report to ``<out_dir>/<run_id>.json``; return the path."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{report.run_id}.json"
    payload = json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2)
    path.write_text(payload + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# strata_gates writer (M20 + Wave 4 Task 13 / OI-4)
# ---------------------------------------------------------------------------

#: Suites whose gates are recorded in ``km.strata_gates`` (OI-4 key mapping).
#: ONLY ``stage='extraction'`` rows drive ``claims.advisory`` (FR-E2 is an
#: extraction-strata mechanism); resolution/contradiction rows are recorded for
#: reporting + the Design §9 feature gates (link-precision/burn-in read them later).
_WRITE_SUITES = ("extraction", "resolution", "contradiction")

#: GateResult.metric → strata_gates.metric per OI-4 (the stored column carries the
#: pinned short name, not the scorer's gate-metric name).
_METRIC_ALIAS: dict[str, dict[str, str]] = {
    "resolution": {"false_merge_rate": "false_merge", "false_split_rate": "false_split"},
    "contradiction": {"per_type_accuracy": "type_accuracy"},
}


def _suite_rows(suite_report: SuiteReport) -> list[dict]:
    """Map one suite's per-stratum + suite-level GateResults to ``km.strata_gates``
    row dicts per the OI-4 key mapping:

    * extraction  → ``(source_type, language, 'extraction', 'f1'|'modality_accuracy')`` (per stratum)
    * resolution  → ``('*', <language|'*'>, 'resolution', 'false_merge'|'false_split')``
    * contradiction → ``('*', '*', 'contradiction', 'type_accuracy'[:<ttype>])``

    ``'*'`` is a literal sentinel (storable since migration 0004 widened
    ``source_type`` to text). Only extraction rows carry a real ``source_type``.
    """
    suite = suite_report.suite
    if suite not in _WRITE_SUITES:
        return []
    alias = _METRIC_ALIAS.get(suite, {})
    rows: list[dict] = []
    for gate in suite_report.gates:
        if gate.report_only:
            # Fable r1 finding 2: a report-only bar must not become a km.strata_gates row.
            # Such a row carries `passing`, drives the FR-E2 advisory_sweep flip logic and is
            # rendered by `km status` and the admin UI — so "no verdict" would hold on stdout
            # and NOWHERE else, which is the OI-386 defect moved one layer down.
            continue
        if suite == "extraction":
            if gate.stratum is None:  # suite-level (link_precision) excluded
                continue
            source_type = gate.stratum["source_type"]
            language = gate.stratum["language"]
        elif suite == "resolution":
            source_type = "*"
            language = gate.stratum["language"] if gate.stratum else "*"
        else:  # contradiction
            source_type = "*"
            language = "*"
        rows.append(
            {
                "source_type": source_type,
                "language": language,
                "stage": suite,
                "metric": alias.get(gate.metric, gate.metric),
                "measured": gate.measured,
                "threshold": gate.threshold,
                "passing": gate.passing,
            }
        )
    return rows


def _extraction_strata(rows: list[dict]) -> list[tuple[str, str]]:
    seen: dict[tuple[str, str], None] = {}
    for r in rows:
        if r["stage"] == "extraction":
            seen[(r["source_type"], r["language"])] = None
    return list(seen)


def _live_rows(report: EvalReport) -> list[dict]:
    """The rows a gate write carries — computed BEFORE any database work.

    OI-686 K5 (lane s143-k5write, D-579), FAIL CLOSED: a LIVE extraction suite writes ONLY the r3 governing rows
    (:func:`km.evalx.t1_governing.governing_rows` — every pin door re-run, one f1 row per barred cell, the evidence
    stamp minted there). The exact scorer's extraction GateResults never become rows: before K5 they were
    upserted 1:1 and stayed "suspect — under OI-487" (no matcher key). A live extraction suite with no r3 reading
    REFUSES; resolution / contradiction rows are unchanged.
    """
    live_rows: list[dict] = []
    for suite_report in report.suites:
        if suite_report.suite not in _WRITE_SUITES:
            continue
        if suite_report.adapter.kind != "live":
            # Stub numbers must never poison FR-E2 / feature gates. Extraction stubs
            # RAISE (guarded before we get here); resolution/contradiction stubs skip.
            continue
        if suite_report.suite == "extraction":
            if suite_report.t1_governing is None:
                raise T1GoverningRefused(
                    "refusing to write extraction strata_gates rows without the r3 governing reading "
                    "(OI-686 K5): the exact scorer's rows are never written as governing rows"
                )
            live_rows.extend(governing_rows(suite_report.t1_governing))
            continue
        live_rows.extend(_suite_rows(suite_report))
    return live_rows


def _write_and_sweep(conn: Connection, report: EvalReport, live_rows: list[dict]) -> list[dict]:
    """Upsert the rows, return per-metric flips, and enqueue one ``advisory_sweep`` job per extraction stratum whose
    EFFECTIVE degradation state flipped — all in the caller's transaction (atomic: gate write + sweep enqueue can't
    tear).

    The write, the crossing rule and the OI-42 three-state reasoning behind it live in
    :func:`km.claims.spot_check.write_gate_rows`, shared with the language silver spot check
    (E8 §A6.3) so the two writers cannot drift. The rows come from :func:`_live_rows`.
    """
    ext_strata = _extraction_strata(live_rows)
    # OI-192 / D-IMPL-240 A4: this harness scores the W2 SYNTHETIC gold and transfers the
    # reading onto a real corpus — `T1-transferred (known-weak)`, which is what every gate row
    # on live km is. Resolution / contradiction rows carry no denominators (`evidence` {}); the
    # OI-686 K5 extraction rows carry the r3 instrument's evidence on the row dict.
    return write_gate_rows(
        conn, live_rows, eval_run_id=report.run_id, cells=ext_strata, trust=Trust.T1
    )


def write_strata_gates(engine: Engine | Connection | None, report: EvalReport) -> list[dict]:
    """Upsert the writable suites' GateResults into ``km.strata_gates`` and enqueue
    FR-E2 ``advisory_sweep`` jobs for extraction strata whose degradation flipped.

    Writes ``extraction`` (per-stratum), ``resolution`` and ``contradiction`` rows
    (OI-4 key mapping). Raises :class:`StubGateError` (before touching the database)
    when the **extraction** suite's adapter is not ``kind == "live"`` — behavior
    unchanged; resolution/contradiction stubs are silently skipped (stub numbers
    never write). Returns the per-metric flip list
    ``[{source_type, language, stage, metric, was_passing, now_passing}]`` — the
    genuine crossings this run produced. Accepts an :class:`Engine` (own
    transaction) or an open :class:`Connection` (caller owns the transaction —
    integration tests that roll back).
    """
    for suite_report in report.suites:
        if suite_report.suite == "extraction" and suite_report.adapter.kind != "live":
            raise StubGateError(
                f"refusing to write strata_gates from adapter "
                f"{suite_report.adapter.name!r} (kind={suite_report.adapter.kind!r}): "
                f"only kind='live' results may drive FR-E2 degradation"
            )
    writable = [s for s in report.suites if s.suite in _WRITE_SUITES and s.adapter.kind == "live"]
    if not writable:
        return []
    # OI-686 K5: every row (and every r3 pin door) is settled BEFORE a connection is touched.
    live_rows = _live_rows(report)
    if isinstance(engine, Engine):
        with engine.begin() as conn:
            return _write_and_sweep(conn, report, live_rows)
    if isinstance(engine, Connection):
        return _write_and_sweep(engine, report, live_rows)
    raise TypeError(f"engine must be an Engine or Connection, got {type(engine).__name__}")
