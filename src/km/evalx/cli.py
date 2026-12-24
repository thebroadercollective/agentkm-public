"""`km-eval` CLI — the evaluation harness (Wave 1, Task 11; FR-E1, addendum M28).

Thin click wrapper over :mod:`km.evalx.runner` (the library interface pytest
drives directly — the wave's "pytest-based CLI" D-IMPL). Six suites; ``all``
expands to every suite.

Exit codes (pinned by the wave plan):

- ``run``: 0 even when gates fail (gates are information in Wave 1 — the
  JSON report carries the passing flags); 1 on validation/execution errors;
  2 when ``--write-gates`` meets a stub adapter (StubGateError), or a governing T1 / production extraction
  gate write refuses (T1GoverningRefused; OI-1106: production needs ``--production-extraction-write-ruling``);
  **3 when a LIVE adapter's gold is not about the corpus under test** (OI-341 R7,
  owner-ruled session 81): membership below the pre-registered floor makes every
  quality gate an explicit SKIP, the full report is still written, and the run
  refuses. ``--allow-unmeasured`` downgrades that 3 to 0 and stamps
  ``unmeasured_allowed`` into the report. Stub adapters are unaffected.
- ``validate`` / ``hash`` (without ``--write``): 1 on any violation/mismatch
  (the CI checks).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click

from km.claims.strata import trusted_by_ruling
from km.common.config import REPO_ROOT, Config, driver_dsn, load_config
from km.common.db import make_engine
from km.evalx import runner
from km.evalx.goldset import SUITES as GOLD_SUITES
from km.evalx.goldset import GoldValidationError, load_suite
from km.evalx.goldtool import gold as gold_group
from km.evalx.report import EvalReport, StubGateError
from km.evalx.t1_governing import T1GoverningRefused, governing_rows

#: CLI suite choices — the six gold suites plus "all".
SUITES = (*GOLD_SUITES, "all")


def _expand(suite: str) -> list[str]:
    return list(GOLD_SUITES) if suite == "all" else [suite]


def _gold_root(gold: Path | None, config: Config) -> Path:
    if gold is not None:
        return gold
    configured = config.toml.get("eval", {}).get("gold_root", "eval/gold")
    path = Path(configured)
    return path if path.is_absolute() else REPO_ROOT / path


def _out_dir(out: Path | None, config: Config) -> Path:
    if out is not None:
        return out
    configured = config.toml.get("eval", {}).get("report_dir", "eval/reports")
    path = Path(configured)
    return path if path.is_absolute() else REPO_ROOT / path


def _gate_line(suite: str, gate) -> str:
    """One gate line (shared by the standard and saturation gate sets).

    OI-386: a bar declared REPORT-ONLY renders its measurement and NO verdict — the words
    PASS and FAIL never appear on its line. A run against a DRAFT pre-registration printed
    six ``PASS`` verdicts on bars that pre-registration declares report-only, and anyone
    quoting the log quoted a gate result the PREREG says does not exist.
    """
    where = "suite" if gate.stratum is None else "/".join(gate.stratum.values())
    if getattr(gate, "report_only", False):
        return (
            f"{suite:>13}  {gate.gate:<34} {where:<22} "
            f"REPORT-ONLY measured={gate.measured:.4f} (no verdict)"
        )
    status = "PASS" if gate.passing else "FAIL"
    return (
        f"{suite:>13}  {gate.gate:<34} {where:<22} "
        f"measured={gate.measured:.4f} threshold={gate.threshold:.4f}  {status}"
    )


def _skip_line(suite: str, skip) -> str:
    """One SKIPPED line for a saturation gate whose inputs were absent (OI-87/OI-89).

    An unmeasured gate is surfaced EXPLICITLY — the green-by-omission bug is a MISSING line, so a
    skipped gate must be visible, never silently dropped."""
    where = "suite" if skip.stratum is None else "/".join(skip.stratum.values())
    return f"{suite:>13}  {skip.gate:<34} {where:<22} SKIPPED (unmeasured: {skip.reason})"


def _echo_gate_summary(report: EvalReport) -> None:
    for suite_report in report.suites:
        # Saturation gates/skips (OI-87) ride on the extraction suite report as extra fields when
        # a live extraction run wired them; getattr keeps this robust for suites without them.
        sat_gates = getattr(suite_report, "saturation_gates", [])
        sat_skips = getattr(suite_report, "saturation_skips", [])
        skips = getattr(suite_report, "skips", [])
        membership = getattr(suite_report, "gold_membership", None)
        if membership is not None and membership.get("status") == "measured":
            click.echo(
                f"{suite_report.suite:>13}  gold membership (pre-flight)        "
                f"{membership['present']}/{membership['anchors']} anchor docs "
                f"({membership['membership_fraction']:.4f}) in {membership['manifest_path']}"
            )
        elif membership is not None:
            click.echo(
                f"{suite_report.suite:>13}  gold membership (pre-flight)        "
                f"UNAVAILABLE ({membership.get('reason', 'unknown')})"
            )
        if not suite_report.gates and not sat_gates and not sat_skips and not skips:
            click.echo(f"{suite_report.suite:>13}  (no gates configured in Wave 1 — metrics only)")
            continue
        for gate in suite_report.gates:
            click.echo(_gate_line(suite_report.suite, gate))
        for gate in sat_gates:
            click.echo(_gate_line(suite_report.suite, gate))
        for skip in skips:
            click.echo(_skip_line(suite_report.suite, skip))
        for skip in sat_skips:
            click.echo(_skip_line(suite_report.suite, skip))
        reading = getattr(suite_report, "t1_governing", None)
        if reading is not None:
            # OI-686 K5 + R-143-74: the r3 reading the gate write carried (or would carry) — ONE pooled
            # verdict per language, named as pooled, with the number of cells it is written onto.
            try:
                # R-147-198: a language trusted by owner ruling keeps its REPORTED figure (report_only lifts the
                # ruling door for this display only); the gate write still refuses it.
                ruled = trusted_by_ruling()
                by_lang: dict[str, list[dict]] = {}
                for row in governing_rows(reading, report_only=True):
                    by_lang.setdefault(row["language"], []).append(row)
                for language, lang_rows in sorted(by_lang.items()):
                    row = lang_rows[0]
                    pooling = row["evidence"]["pooling"]
                    target = (
                        "REPORT-ONLY, trusted by owner ruling: no row is written"
                        if language in ruled
                        else f"written onto {len(lang_rows)} cells"
                    )
                    click.echo(
                        f"{suite_report.suite:>13}  {'t1_governing_f1_lower (r3)':<34} "
                        f"{'POOLED/' + language:<22} measured={row['measured']:.4f} "
                        f"threshold={row['threshold']:.4f}  {'PASS' if row['passing'] else 'FAIL'}"
                        f"  (one pooled verdict over {pooling['gold']} gold facts, {target}; "
                        f"{pooling['ruling']})"
                    )
            except T1GoverningRefused as exc:
                click.echo(f"{suite_report.suite:>13}  t1_governing REFUSED: {exc}")


def _echo_unused_report_only(report: EvalReport, config: Config) -> None:
    """Name declared report-only bars that no suite in THIS run produced.

    A notice, not a refusal (the refusal for an unknown NAME lives in
    ``runner.report_only_gates``): km.toml is global, so declaring a retrieval bar and then
    running ``--suite task`` is legitimate. What is not legitimate is assuming a declaration
    took effect when no bar carried it — this line is what tells the difference.
    """
    declared = set(config.toml.get("eval", {}).get("report_only_gates", []) or [])
    if not declared:
        return
    produced = {
        g.gate.split(" (", 1)[0].strip()
        for suite_report in report.suites
        for g in suite_report.gates
    } | {
        skip.gate.split(" (", 1)[0].strip()
        for suite_report in report.suites
        for skip in getattr(suite_report, "skips", [])
    }
    unused = sorted(str(name) for name in declared if str(name) not in produced)
    if unused:
        click.echo(
            f"note: [eval].report_only_gates declared {len(unused)} bar(s) that this run "
            f"produced no result for: {', '.join(unused)} (not an error — the suite may not "
            "have run, or its [gates] threshold may be unconfigured)",
            err=True,
        )


@click.group()
def cli() -> None:
    """KM evaluation harness."""


@cli.command("run")
@click.option("--suite", type=click.Choice(SUITES), default="all", show_default=True)
@click.option("--adapter", "adapter_name", default="stub-perfect", show_default=True)
@click.option("--gold", "gold", type=click.Path(path_type=Path), default=None)
@click.option("--out", "out", type=click.Path(path_type=Path), default=None)
@click.option("--write-gates/--no-write-gates", default=False, show_default=True)
@click.option(
    "--allow-unmeasured",
    is_flag=True,
    default=False,
    help=(
        "Downgrade the exit-3 refusal (a live run whose gold is not about this corpus) to 0 "
        "and stamp the report as knowingly unmeasured. For the legitimate case of running a "
        "pack against a corpus it only partly covers."
    ),
)
@click.option(
    "--prereg",
    "prereg_path",
    type=click.Path(path_type=Path),
    default=None,
    help=(
        "The pre-registration this run is pinned to. REFUSES (exit 1) unless the file "
        "carries a `pinned_tag: <annotated tag>` line in its first 20 lines, that tag "
        "resolves, the file is TRACKED, and it is unchanged since the tag; stamps its path, "
        "sha256, pinned tag and prereg_verified into the report header (OI-386)."
    ),
)
@click.option(
    "--extractor-prompt",
    "extractor_prompt",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    default=None,
    help=(
        "Measure a non-deployed extractor prompt ARM: a prompt FILE PATH (never an arm "
        "name — the arm registry lives in eval tooling, not in src/km). The file is rendered "
        "through the production renderer and threaded into the live extraction adapter's "
        "extract_chunks call; its id, rendered sha256 and file sha256 are stamped into the "
        "report header. Absent = the deployed prompts/extractor/v1.md, byte for byte."
    ),
)
@click.option(
    "--fanout-k",
    "fanout_k",
    type=int,
    default=None,
    help=(
        "Width of the per-item prediction loop (OI-390). 1 = the serial loop. >1 maps the "
        "items over that many threads through km.common.fanout.run_fanout and REFUSES on an "
        "adapter that does not declare fanout_safe (it must open no DB connection); "
        "admission stays at the dispatcher. Absent = AUTO (OI-428): the live retrieval and "
        "task adapters run at the MIN of the dispatcher's caps over every engine the path "
        "touches (task: generate + km-rerank -> 8 in the retrieval phase) over "
        "km.common.bounded_run, and an explicit width above that min is REFUSED; every other "
        "adapter runs the serial loop."
    ),
)
@click.option(
    "--prereg-unverified",
    is_flag=True,
    default=False,
    help=(
        "Name the --prereg document WITHOUT verifying its pin, and stamp "
        "`prereg_verified: false` into the report header. For dry-runs against a "
        "pre-registration that is deliberately not committed — never for a run whose "
        "numbers will be quoted."
    ),
)
@click.option(
    "--production-extraction-write-ruling",
    "production_extraction_write_ruling",
    default=None,
    metavar="R-<session>-<n>",
    help=(
        "OI-1106 (INV.05, R-143-91): a LIVE extraction --write-gates run against the production database is "
        "REFUSED (exit 2) unless this names the owner ruling that permits the write. The T1 extraction check is "
        "report-only; never pass this without that ruling. A clone or lane database needs no ruling."
    ),
)
def run_cmd(
    suite: str,
    adapter_name: str,
    gold: Path | None,
    out: Path | None,
    write_gates: bool,
    allow_unmeasured: bool,
    prereg_path: Path | None,
    prereg_unverified: bool,
    extractor_prompt: Path | None,
    fanout_k: int | None,
    production_extraction_write_ruling: str | None,
) -> None:
    """Run eval suite(s) against an adapter; write the scored-JSON report."""
    config = load_config()
    gold_root = _gold_root(gold, config)
    out_dir = _out_dir(out, config)
    if prereg_unverified and prereg_path is None:
        click.echo("error: --prereg-unverified needs --prereg <path>", err=True)
        sys.exit(1)
    prereg: dict[str, object] | None = None
    if prereg_path is not None:
        # BEFORE the run: an unpinned pre-registration must cost nothing to discover.
        try:
            prereg = (
                runner.unverified_prereg_stamp(prereg_path)
                if prereg_unverified
                else runner.verify_prereg_pin(prereg_path)
            )
        except runner.PreregPinError as exc:
            click.echo(f"error: {exc}", err=True)
            sys.exit(1)
        if prereg_unverified:
            click.echo(
                f"warning: {prereg_path} was NOT verified (--prereg-unverified); the report "
                "header carries prereg_verified: false. Nothing measured under it is "
                "pre-registered.",
                err=True,
            )
    try:
        report = runner.run(
            _expand(suite),
            gold_root=gold_root,
            adapter_name=adapter_name,
            out_dir=out_dir,
            write_gates=write_gates,
            config=config,
            allow_unmeasured=allow_unmeasured,
            prereg=prereg,
            extractor_prompt_path=extractor_prompt,
            fanout_k=fanout_k,
            production_extraction_write_ruling=production_extraction_write_ruling,
        )
    except (StubGateError, T1GoverningRefused) as exc:
        click.echo(f"error: {exc}", err=True)
        sys.exit(2)
    except Exception as exc:  # noqa: BLE001 - CLI boundary: exit 1 with the message
        click.echo(f"error: {exc}", err=True)
        sys.exit(1)
    _echo_gate_summary(report)
    _echo_unused_report_only(report, config)
    if write_gates:
        _echo_sweep_summary(report, config)
    click.echo(f"report: {Path(out_dir) / (report.run_id + '.json')}")
    # OI-341 R7 (owner-RULED, session 81): a gold set that is not about this corpus is not a
    # failing gate — it is an INVALID run, the same class as a stub adapter meeting
    # --write-gates. §G.10's steps 6-7 entered a run log as "COMPLETE" over an exit 0
    # precisely because nothing here refused. The report is always written first.
    unmeasured = [s.suite for s in report.suites if getattr(s, "unmeasured", False)]
    if unmeasured:
        if allow_unmeasured:
            click.echo(
                f"warning: unmeasured suite(s) {', '.join(unmeasured)} — allowed by "
                f"--allow-unmeasured (report stamped unmeasured_allowed)",
                err=True,
            )
        else:
            click.echo(
                f"error: gold not about this corpus — suite(s) {', '.join(unmeasured)} are "
                f"UNMEASURED, quality gates skipped. Re-run with --allow-unmeasured to "
                f"accept a partially covering pack.",
                err=True,
            )
            sys.exit(3)


def _echo_sweep_summary(report: EvalReport, config: Config) -> None:
    """Surface the FR-E2 ``advisory_sweep`` jobs that ``write_strata_gates`` enqueued
    (transactionally, alongside the gate write) for this run's extraction-stratum
    degradation flips. Best-effort operator feedback — a live ``--write-gates`` run
    already reached Postgres, but never let an observability read fail the command."""
    from sqlalchemy import text

    from km.common.db import make_engine

    try:
        driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
        engine = make_engine(config)
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT payload->>'source_type' AS st, payload->>'language' AS lang,"
                    "       payload->>'failing' AS failing"
                    "  FROM km.jobs"
                    " WHERE stage = 'advisory_sweep'"
                    "   AND payload->>'eval_run_id' = :rid"
                ),
                {"rid": report.run_id},
            ).all()
    except Exception as exc:  # noqa: BLE001 - observability only, never fail the run
        click.echo(f"note: could not read enqueued advisory sweeps ({exc})", err=True)
        return
    if not rows:
        return
    click.echo(f"advisory sweeps enqueued (FR-E2): {len(rows)}")
    for r in rows:
        click.echo(f"  {r.st}/{r.lang}  failing={r.failing}")


@cli.command("validate")
@click.option("--suite", type=click.Choice(SUITES), default="all", show_default=True)
@click.option("--gold", "gold", type=click.Path(path_type=Path), default=None)
@click.option("--corpus", "corpus", type=click.Path(path_type=Path), default=None)
def validate_cmd(suite: str, gold: Path | None, corpus: Path | None) -> None:
    """Validate gold suites: loader rules + corpus/worldspec cross-checks + volume floors."""
    config = load_config()
    gold_root = _gold_root(gold, config)
    corpus_root = corpus if corpus is not None else runner.corpus_root_for(gold_root)
    violations: list[str] = []
    for one in _expand(suite):
        try:
            gold_suite = load_suite(gold_root, one, corpus_root=corpus_root)
        except GoldValidationError as exc:
            violations.extend(f"{one}: {v}" for v in exc.violations)
            continue
        for warning in gold_suite.warnings:
            click.echo(f"warning: {warning}")
        # OI-384: the manifest's named floor waivers are read HERE too, so `validate` and
        # `run` agree about what is waived. A waived shortfall is still PRINTED — loudly,
        # with its reason — it just does not count toward the exit-1 total; a waiver that
        # only worked at run time would leave the repo's own gold permanently red in CI
        # and would teach readers to ignore the line.
        check = runner.check_volume_floors(
            one,
            gold_suite.items,
            provenance=gold_suite.manifest.provenance,
            stage=runner.manifest_stage(gold_root / one),
            waiver=runner.manifest_floor_waiver(gold_root / one),
        )
        counts = check.counts
        floor_violations = runner.unwaived_violations(check)
        for name, reason in check.waiver_reasons.items():
            click.echo(f"waived floor: {one}: {name} — {reason}")
        for name, reason in check.waivers_discharged.items():
            # Fable r1 finding 8: a waiver whose floor is now MET is silently inert — it
            # silences nothing, but nothing confirms the discharge either, so the manifest
            # row lives on forever. Say it, so the row comes out.
            click.echo(
                f"waiver DISCHARGED (floor now met — remove the manifest row): "
                f"{one}: {name} — {reason}"
            )
        if one == "contradiction" and corpus_root is not None:
            floor_violations.extend(
                runner.worldspec_realization_violations(gold_suite.items, corpus_root)
            )
        click.echo(
            f"{one}: {counts['total']} items; "
            f"strata: {json.dumps(gold_suite.manifest.strata_counts, ensure_ascii=False, sort_keys=True)}"
        )
        violations.extend(floor_violations)
    if violations:
        for violation in violations:
            click.echo(f"violation: {violation}", err=True)
        click.echo(f"{len(violations)} violation(s)", err=True)
        sys.exit(1)
    click.echo("validation clean")


@cli.command("hash")
@click.option("--suite", type=click.Choice(SUITES), required=True)
@click.option("--gold", "gold", type=click.Path(path_type=Path), default=None)
@click.option("--write", is_flag=True, default=False)
def hash_cmd(suite: str, gold: Path | None, write: bool) -> None:
    """Recompute manifest content_hash/item_count/strata_counts; --write rewrites them."""
    config = load_config()
    gold_root = _gold_root(gold, config)
    errors: list[str] = []
    stale: list[str] = []
    for one in _expand(suite):
        try:
            changed, computed = runner.refresh_manifest(gold_root, one, write=write)
        except GoldValidationError as exc:
            errors.extend(exc.violations)
            continue
        if not changed:
            click.echo(f"{one}: manifest up to date ({computed['item_count']} items)")
        elif write:
            click.echo(
                f"{one}: manifest updated ({computed['item_count']} items, "
                f"content_hash={computed['content_hash']})"
            )
        else:
            stale.append(one)
            click.echo(
                f"{one}: manifest OUT OF DATE (recomputed {computed['item_count']} items, "
                f"content_hash={computed['content_hash']}) — run `km-eval hash "
                f"--suite {one} --write`",
                err=True,
            )
    if errors:
        for error in errors:
            click.echo(f"error: {error}", err=True)
        sys.exit(1)
    if stale:
        sys.exit(1)


@cli.command("template")
@click.option("--suite", type=click.Choice(GOLD_SUITES), required=True)
def template_cmd(suite: str) -> None:
    """Print a commented blank JSONL line for a suite's item model (M28 annotation template)."""
    click.echo(runner.template_text(suite), nl=False)


@cli.command("saturation-forensics")
@click.option(
    "--doc",
    "docs",
    multiple=True,
    help="doc_id (UUID) or documents.filename; repeatable. Default: every extracted doc.",
)
@click.option("--out", "out", type=click.Path(path_type=Path), default=None)
@click.option(
    "--format", "fmt", type=click.Choice(["text", "json"]), default="text", show_default=True
)
def saturation_forensics_cmd(docs: tuple[str, ...], out: Path | None, fmt: str) -> None:
    """OI-80 model-free saturation forensics: replay the shipped stop rule from the persisted
    chunk_extractions payload, self-check fidelity against extraction_passes, and emit the
    novelty ladder, the corpus truncation-cost table, and the sighting-identity (over-merge)
    audit. Strictly READ-ONLY — issues only SELECTs, never writes to km."""
    from km.claims.resolve import _polarity_fold_enabled
    from km.evalx import saturation_forensics as sf

    config = load_config()
    # OI-204: the shipped-key reproduction must run under the SAME
    # [resolution].polarity_fold_enabled the live resolve reads (same helper, same km.toml),
    # or the G-P shipped-vs-strict divergence readout misreports post-flip.
    fold = _polarity_fold_enabled(config.toml)
    out_path = out if out is not None else _out_dir(None, config) / "saturation-forensics.json"
    try:
        driver_dsn(allow_production=True)  # OI-570: an unset DSN refuses (no /etc/km/env fallback)
        engine = make_engine(config)
        with engine.connect() as conn:
            if docs:
                doc_ids = [sf.resolve_doc_ref(conn, d) for d in docs]
            else:
                doc_ids = sf.list_doc_ids(conn)
            bundles = [sf.doc_forensics(conn, did, fold=fold) for did in doc_ids]
            trunc = sf.truncation_recall_cost(conn, doc_ids)
    except Exception as exc:  # noqa: BLE001 - CLI boundary: exit 1 with the message
        click.echo(f"error: {exc}", err=True)
        sys.exit(1)

    corpus_identity = sf.sighting_identity_corpus(bundles)
    report = {
        "docs": [b.model_dump() for b in bundles],
        "truncation_cost": [c.model_dump() for c in trunc],
        # OI-117 work item (i): the corpus-level identity aggregate the tool never emitted, which
        # is why E-final's 25.8 % / 29.5 % had to be derived by hand.
        "identity_corpus": corpus_identity.model_dump(),
    }
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str))

    if fmt == "json":
        click.echo(json.dumps(report, ensure_ascii=False, default=str))
    else:
        for b in bundles:
            _echo_forensics_doc(b)
        _echo_truncation(trunc)
        _echo_identity_corpus(corpus_identity)
    click.echo(f"report: {out_path}")


def _echo_forensics_doc(b) -> None:
    """One document's forensic block: fidelity line, novelty ladder, sighting-identity audit."""
    name = b.filename or b.doc_id
    f = b.fidelity
    click.echo(f"\n=== {name} ({b.doc_id}) ===")
    click.echo(
        f"  fidelity: claims_emitted exact {f.emitted_exact_passes}/{f.total_passes}, "
        f"claims_new exact {f.new_exact_passes}/{f.total_passes}, "
        f"total |Δclaims_new| = {f.total_new_abs_delta}"
    )
    click.echo("  novelty ladder (new per valid pass):")
    for level in sf_levels(b.ladder):
        click.echo(f"    {level:<22} {b.ladder.levels[level]}")
    a = b.identity
    click.echo(
        f"  sighting identity: {a.total_claims} claims / {a.total_shipped_keys} shipped keys / "
        f"{a.total_strict_keys} honest keys"
    )
    click.echo(
        f"    singleton rate  shipped={a.shipped_singleton_rate:.3f}  "
        f"honest={a.strict_singleton_rate:.3f}"
    )
    click.echo(
        f"    over-merge: {a.keys_pooling_2plus_facts} shipped keys pool >=2 distinct facts; "
        f"{a.escaped_demotion_claims} claims escape demotion on another fact's votes"
    )


def sf_levels(ladder):
    from km.evalx.saturation_forensics import LADDER_LEVELS

    return [lv for lv in LADDER_LEVELS if lv in ladder.levels]


def _echo_truncation(trunc) -> None:
    click.echo("\n=== corpus truncation cost (span-granularity novelty, L4) ===")
    for c in trunc:
        click.echo(
            f"  stop after pass {c.k}: lose {c.lost}/{c.total} newly-touched spans "
            f"({c.pct * 100:.1f}%)"
        )


def _echo_identity_corpus(a) -> None:
    """OI-117: the corpus identity aggregate, printed beside the per-document identity blocks.

    Owner ruling 25 retired `single_sighting` as a TRUST signal, so this block says what the
    number is a property of — the shipped identity KEY — in the pinned words, every time it is
    rendered. The claims' advisory state is untouched by anything here: this command issues only
    SELECTs.

    ⚠ Placement, stated precisely because an earlier draft overstated it: this renders inside
    ``km-eval saturation-forensics``, which prints per-document forensics and the truncation cost —
    **no stratum verdict appears in this command at all**. The stratum-verdict surface
    (``km.evalx.report``) is untouched by lane P, so OI-117's re-label is PARTIAL: the ``km status``
    advisory line and ``km.common.degradations.probes`` are lane S's, and the label constant
    (:data:`~km.evalx.saturation_forensics.SINGLE_SIGHTING_LABEL`) is exported for them to reuse.
    """
    from km.evalx.saturation_forensics import SINGLE_SIGHTING_LABEL

    click.echo("\n=== corpus sighting identity (OI-117) ===")
    click.echo(f"  {SINGLE_SIGHTING_LABEL}")
    click.echo(
        f"  {a.n_documents} docs / {a.total_claims} claims: "
        f"{a.total_shipped_keys} shipped keys vs {a.total_strict_keys} honest keys "
        f"= {a.key_collapse_share * 100:.1f}% key collapse"
    )
    click.echo(
        f"  {a.keys_pooling_2plus_facts} shipped keys ({a.keys_pooling_2plus_share * 100:.1f}%) "
        f"pool >=2 distinct facts"
    )
    click.echo(
        f"  {a.escaped_demotion_claims} sightings ({a.escaped_demotion_share * 100:.1f}%) "
        f"escape single_sighting demotion on another fact's votes"
    )
    click.echo(
        f"  singleton rate  shipped={a.shipped_singleton_rate:.3f}  "
        f"honest={a.strict_singleton_rate:.3f}"
    )


#: The annotation-workflow subcommands (M28, Task B6): ``gold template-emit /
#: convert / validate``. Defined in :mod:`km.evalx.goldtool`, mounted here.
cli.add_command(gold_group)


if __name__ == "__main__":
    cli()
