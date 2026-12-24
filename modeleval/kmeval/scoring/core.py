"""The suite-agnostic scoring driver (DESIGN §8.2 step 4, §7.2; plan Rev 2 §6 L4s "Scorings").

``score_run`` turns a run's recorded outputs + calls into a new, versioned scoring: per-unit
``item_results``, per-language ``run_metrics`` with bootstrap CIs, and ``issues``. Old scorings are
kept; one scoring per run is ``current``. The per-suite logic sits behind :class:`SuiteScorer` (later
lanes), which owns its own judge calls and reports the judge's identity and canary outcomes.

One scoring row spans the run's suites: the first suite creates it, further suites are appended with
``scoring_id=``. Per-suite facts that the v1 schema has no column for are kept in ``run_metrics`` under
RESERVED metric ids starting with ``_`` (never registry ids; readers skip them):

- ``_judge_canary`` (language ``all``): value = canary accuracy, ci = Wilson 95%, n = canaries judged;
- ``_judge_canary_unanswered`` (language ``all``): value = canaries without a judgement, n = canaries asked,
  and ``_judge_canary_unanswered:<defect>``: the same per planted-defect kind. Always written beside
  ``_judge_canary`` (0 included); a scoring without the row is older, and counted them as wrong;
- ``_disq:<ISSUE>`` (language ``all``): value = count of a fired critical issue (a disqualifier);
- ``_noise_floor`` / ``_mdd`` (per language): the pack's calibration readings, copied at scoring time.

Clustered units (DESIGN §4.4a): a :class:`UnitResult` may carry a ``cluster_id`` (extract: the item, i.e.
the frozen batch, because chunks of one batch are correlated). It is persisted in
``item_results.metrics`` under the reserved key ``_cluster``; when a suite's units carry clusters, every
bootstrap (headline CI, metric CIs, compare's paired deltas) resamples clusters instead of units. A unit
without a cluster in a clustered suite is its own cluster.

``scorings.scorer_version`` and ``scorings.judge_prompt_sha`` hold ``suite=value`` pairs joined by ``;``
in suite order (see :func:`parse_suite_map`).
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

import numpy as np

from kmeval import db
from kmeval.issues import DetectorContext, IssueResult, disqualifiers, run_detectors
from kmeval.judge.canary import Unanswered, is_reliable, judge_canary_accuracy, short_kinds
from kmeval.packs import Manifest, Pack
from kmeval.registry import AGG_LANGUAGES, LANGUAGES, SUITES
from kmeval.stats import DEFAULT_RESAMPLES, DEFAULT_SEED, bootstrap_mean

META_CANARY = "_judge_canary"
META_CANARY_UNANSWERED = "_judge_canary_unanswered"  # + ":<defect>" for one planted-defect kind
META_DISQ = "_disq:"
META_NOISE = "_noise_floor"
META_MDD = "_mdd"
META_CLUSTER = "_cluster"  # reserved key in item_results.metrics: the unit's bootstrap cluster
META_LANG_UNCAL = "_lang_uncalibrated"  # 1.0: the pack's per-language verdicts are indicative only
META_FLOOR_PROV = (
    "_noise_floor_provisional"  # 1.0: the pack's noise floor was measured on an earlier pack's runs
)
META_DETECTS = (
    "_detects_at"  # the smallest planted (known-worse) headline drop the calibration showed detected
)
META_CALIB = "_calib_sha"  # 48-bit prefix of sha256(canonical pack calibration) the scoring applied
META_DRIFT = "_judge_drift"  # judge identity drift during the scoring (value = distinct drifted models)
CI_RESAMPLES = 1_000  # resamples for non-headline metric CIs (a Python aggregate call per resample)
_HEADLINE_TOL = 1e-9


@dataclass(frozen=True)
class UnitResult:
    """One scored bootstrap unit (chunk / question / pair). ``score`` is the per-unit headline score
    in the HEADLINE's display units: 0..100 for score100 headlines (controller ruling, API-CONTRACT v1.1 C2:
    no scaling anywhere downstream), the raw utility for adjudication; None = not scored."""

    unit_id: str
    item_id: str
    language: str
    topic: str | None = None
    family: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    judge: dict[str, Any] | None = None
    score: float | None = None
    cluster_id: str | None = None  # bootstrap cluster (None = the unit is resampled on its own)


@dataclass(frozen=True)
class JudgeInfo:
    judge_id: str | None = None
    prompt_sha: str | None = None
    canary_results: Sequence[bool] | None = None  # per JUDGED canary: judge matched the expected label
    #: served models that answered under the alias but differ from the judge identity (the judge client's
    #: ``identity_drift``): recorded as ``_judge_drift`` and refused by compare (re-score first).
    identity_drift: Sequence[str] = ()
    #: per planted-defect kind, (canaries without a judgement, canaries asked); None = not counted
    canary_unanswered: Unanswered | None = None


class SuiteScorer(Protocol):
    """What a per-suite scorer (later lanes) provides."""

    suite: str
    scorer_version: str

    def units(
        self, pack: Pack, item_outputs: Mapping[str, Any], calls: Sequence[Mapping[str, Any]]
    ) -> list[UnitResult]:
        """Every scored unit of the pack. ``item_outputs`` maps EVERY pack item id to its delivered
        output (None for a failed / missing item: the scorer must still emit its units, scored 0)."""
        ...

    def aggregate(self, units: Sequence[UnitResult]) -> dict[str, dict[str, float | None]]:
        """``{metric_id: {en|ru|zh|all: value}}`` over the given units (registry ids only; must be
        a pure function of ``units`` — it is re-called on bootstrap resamples)."""
        ...

    def judge_info(self) -> JudgeInfo:
        """The judge identity, prompt sha and canary outcomes of the last ``units`` call."""
        ...


# ---------------------------------------------------------------------------------------------- helpers


def parse_suite_map(s: str | None) -> dict[str, str]:
    """``"extract=a;generate=b"`` -> ``{"extract": "a", "generate": "b"}`` (empty for None/"")."""
    out: dict[str, str] = {}
    for part in (s or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k] = v
    return out


def _join_suite_map(m: Mapping[str, str]) -> str:
    order = list(SUITES)
    return ";".join(f"{k}={m[k]}" for k in sorted(m, key=lambda k: order.index(k) if k in order else 99))


def _calibration_value(
    cal: Mapping[str, Any], key: str
) -> dict[str, tuple[float, float | None, float | None]]:
    """``calibration[key]`` as ``{lang: (value, lo, hi)}``. Accepted shapes: a number (= ``all``),
    ``{lang: number}`` or ``{lang: {"value", "lo"?, "hi"?}}``."""
    raw = cal.get(key)
    if raw is None:
        return {}
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        return {"all": (float(raw), None, None)}
    if not isinstance(raw, Mapping):
        raise ValueError(f"calibration.{key}: number or object expected")
    out: dict[str, tuple[float, float | None, float | None]] = {}
    for lang, v in cast(Mapping[str, Any], raw).items():
        if lang not in AGG_LANGUAGES:
            raise ValueError(f"calibration.{key}: unknown language {lang!r}")
        if isinstance(v, Mapping):
            vm = cast(Mapping[str, Any], v)
            lo, hi = vm.get("lo"), vm.get("hi")
            out[lang] = (
                float(vm["value"]),
                float(lo) if lo is not None else None,
                float(hi) if hi is not None else None,
            )
        else:
            out[lang] = (float(v), None, None)
    return out


def load_calls(conn: sqlite3.Connection, run_id: str, suite: str) -> list[dict[str, Any]]:
    """The run's NON-superseded call rows for a suite, ordered (item_id, seq, id)."""
    rows = conn.execute(
        "SELECT * FROM calls WHERE run_id = ? AND suite = ? AND superseded = 0 ORDER BY item_id, seq, id",
        (run_id, suite),
    ).fetchall()
    return [dict(r) for r in rows]


def load_item_outputs(conn: sqlite3.Connection, run_id: str, suite: str, pack: Pack) -> dict[str, Any]:
    """``{item_id: output}`` for every pack item; None unless the item finished ``done``."""
    got = {
        r["item_id"]: (json.loads(r["output"]) if r["output"] is not None else None)
        for r in conn.execute(
            "SELECT item_id, output FROM item_status WHERE run_id = ? AND suite = ? AND status = 'done'",
            (run_id, suite),
        )
    }
    return {it.item_id: got.get(it.item_id) for it in pack.items}


def unit_cluster_map(units: Sequence[UnitResult]) -> dict[str, str] | None:
    """``{unit_id: cluster}`` when any unit carries a ``cluster_id`` (others are their own cluster,
    keyed ``"unit:<id>"``); None when no unit does (the plain unit bootstrap)."""
    if not any(u.cluster_id is not None for u in units):
        return None
    return {u.unit_id: (u.cluster_id if u.cluster_id is not None else f"unit:{u.unit_id}") for u in units}


def _validate_units(suite: str, units: Sequence[UnitResult]) -> None:
    ids = [u.unit_id for u in units]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{suite}: duplicate unit ids")
    for u in units:
        if u.language not in LANGUAGES:
            raise ValueError(f"{suite}: unit {u.unit_id} has language {u.language!r}")
        if u.score is not None and not math.isfinite(u.score):
            raise ValueError(f"{suite}: unit {u.unit_id} has a non-finite score")
        if META_CLUSTER in u.metrics:
            raise ValueError(f"{suite}: unit {u.unit_id} uses the reserved metrics key {META_CLUSTER}")


def _validate_aggregate(suite: str, agg: Mapping[str, Mapping[str, float | None]]) -> None:
    known = {m.id for m in SUITES[suite].metrics}
    unknown = sorted(set(agg) - known)
    if unknown:
        raise ValueError(f"{suite}: metrics not in the registry: {unknown}")
    if SUITES[suite].headline not in agg:
        raise ValueError(f"{suite}: aggregate lacks the headline {SUITES[suite].headline}")
    for m, by_lang in agg.items():
        bad = sorted(set(by_lang) - set(AGG_LANGUAGES))
        if bad:
            raise ValueError(f"{suite}.{m}: unknown language keys {bad}")


def _metric_cis(
    scorer: SuiteScorer, units: Sequence[UnitResult], lang: str, metric_ids: Sequence[str], n: int, seed: int
) -> dict[str, tuple[float | None, float | None]]:
    """Percentile-bootstrap 95% CIs of every non-headline metric for one language (``all`` = every unit),
    resampling units (or, for clustered units, whole clusters) and re-calling ``scorer.aggregate``."""
    sub = list(units) if lang == "all" else [u for u in units if u.language == lang]
    if not sub or not metric_ids:
        return {}
    rng = np.random.default_rng(seed)
    dists: dict[str, list[float]] = {m: [] for m in metric_ids}
    cmap = unit_cluster_map(sub)
    if cmap is None:
        groups = [[u] for u in sub]
    else:
        by: dict[str, list[UnitResult]] = {}
        for u in sub:
            by.setdefault(cmap[u.unit_id], []).append(u)
        groups = [by[k] for k in sorted(by)]
    m_groups = len(groups)
    for _ in range(n):
        idx = rng.integers(0, m_groups, size=m_groups)
        agg = scorer.aggregate([u for i in idx for u in groups[int(i)]])
        for mid in metric_ids:
            v = agg.get(mid, {}).get(lang)
            if v is not None and math.isfinite(v):
                dists[mid].append(float(v))
    out: dict[str, tuple[float | None, float | None]] = {}
    for mid, d in dists.items():
        if d:
            lo, hi = np.percentile(np.asarray(d, dtype=np.float64), [2.5, 97.5])
            out[mid] = (float(lo), float(hi))
        else:
            out[mid] = (None, None)
    return out


# ---------------------------------------------------------------------------------------------- driver


@dataclass(frozen=True)
class SuiteScore:
    """Everything ``score_run`` computed for one suite (also returned for tests / callers)."""

    units: list[UnitResult]
    metrics: dict[str, dict[str, tuple[float | None, float | None, float | None, int]]]
    issues: list[IssueResult]
    canary: tuple[float, float, float, int, bool] | None
    #: scorer-specific reserved run_metrics rows ``(language, metric, value, ci_lo, ci_hi, n)`` from the
    #: scorer's optional ``reserved_rows(units)`` hook (e.g. adjudication's ``_conf_hist*``)
    reserved: list[tuple[str, str, float | None, float | None, float | None, int | None]] = field(
        default_factory=list
    )
    drift: tuple[str, ...] = ()
    canary_unanswered: Unanswered | None = None


def compute_suite_score(
    run_id: str,
    suite: str,
    pack: Pack,
    scorer: SuiteScorer,
    item_outputs: Mapping[str, Any],
    calls: Sequence[Mapping[str, Any]],
    preflight: Mapping[str, Any] | None = None,
    n_resamples: int = DEFAULT_RESAMPLES,
    ci_resamples: int = CI_RESAMPLES,
    seed: int = DEFAULT_SEED,
) -> SuiteScore:
    """The pure part of :func:`score_run` (no DB): units, metrics with CIs, issues, canary."""
    del run_id
    if suite not in SUITES:
        raise ValueError(f"unknown suite {suite!r}")
    if pack.manifest.suite != suite or scorer.suite != suite:
        raise ValueError(f"suite mismatch: pack {pack.manifest.suite}, scorer {scorer.suite}, asked {suite}")
    units = scorer.units(pack, item_outputs, calls)
    _validate_units(suite, units)
    agg = scorer.aggregate(units)
    _validate_aggregate(suite, agg)
    headline = SUITES[suite].headline
    others = [m.id for m in SUITES[suite].metrics if m.id in agg and m.id != headline]
    metrics: dict[str, dict[str, tuple[float | None, float | None, float | None, int]]] = {}
    headlines: dict[str, float | None] = {}
    for i, lang in enumerate(AGG_LANGUAGES):
        sub = units if lang == "all" else [u for u in units if u.language == lang]
        scores = {u.unit_id: float(u.score) for u in sub if u.score is not None}
        hv = agg[headline].get(lang)
        if scores:
            cmap = unit_cluster_map([u for u in sub if u.score is not None])
            mean, lo, hi = bootstrap_mean(scores, n=n_resamples, seed=seed, clusters=cmap)
            if hv is None or abs(hv - mean) > _HEADLINE_TOL:
                raise ValueError(f"{suite}: aggregate headline {hv} for {lang} != mean unit score {mean}")
            metrics.setdefault(headline, {})[lang] = (mean, lo, hi, len(scores))
        else:
            if hv is not None:
                raise ValueError(f"{suite}: aggregate headline for {lang} without scored units")
            metrics.setdefault(headline, {})[lang] = (None, None, None, 0)
        headlines[lang] = metrics[headline][lang][0]
        cis = _metric_cis(scorer, units, lang, others, ci_resamples, seed + 10 + i)
        for mid in others:
            v = agg[mid].get(lang)
            lo2, hi2 = cis.get(mid, (None, None)) if v is not None else (None, None)
            metrics.setdefault(mid, {})[lang] = (v, lo2, hi2, len(sub))
    ji = scorer.judge_info()
    canary = (
        judge_canary_accuracy(ji.canary_results, ji.canary_unanswered)
        if ji.canary_results is not None
        else None
    )
    issues = run_detectors(
        DetectorContext(
            suite=suite,
            units=units,
            calls=calls,
            preflight=preflight,
            headlines=headlines,
            manifest=pack.manifest,
        )
    )
    reserved = _reserved_rows(suite, scorer, units)
    return SuiteScore(
        units=list(units),
        metrics=metrics,
        issues=issues,
        canary=canary,
        reserved=reserved,
        drift=tuple(ji.identity_drift),
        canary_unanswered=ji.canary_unanswered if canary is not None else None,
    )


_OWN_META = (META_CANARY, META_NOISE, META_MDD, META_DRIFT)


def _reserved_rows(
    suite: str, scorer: SuiteScorer, units: Sequence[UnitResult]
) -> list[tuple[str, str, float | None, float | None, float | None, int | None]]:
    """The scorer's optional ``reserved_rows(units)`` hook, validated: ``_``-prefixed ids only, never the
    driver's own reserved ids, known languages."""
    hook = getattr(scorer, "reserved_rows", None)
    if not callable(hook):
        return []
    out: list[tuple[str, str, float | None, float | None, float | None, int | None]] = []
    for row in cast(Sequence[Sequence[Any]], hook(units)):
        lang, mid, v, lo, hi, n = row
        if not str(mid).startswith("_") or mid in _OWN_META or str(mid).startswith(META_DISQ):
            raise ValueError(f"{suite}: scorer reserved row id {mid!r} is not a free reserved id")
        if str(mid).startswith(META_CANARY_UNANSWERED):
            raise ValueError(f"{suite}: scorer reserved row id {mid!r} is the driver's own")
        if lang not in AGG_LANGUAGES:
            raise ValueError(f"{suite}: scorer reserved row {mid} has language {lang!r}")
        out.append((str(lang), str(mid), v, lo, hi, n))
    return out


def _run_preflight(conn: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT preflight FROM runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise KeyError(f"no run {run_id}")
    return json.loads(row["preflight"]) if row["preflight"] else None


def score_run(
    conn: sqlite3.Connection,
    run_id: str,
    suite: str,
    pack: Pack,
    suite_scorer: SuiteScorer,
    *,
    scoring_id: str | None = None,
    make_current: bool = True,
    n_resamples: int = DEFAULT_RESAMPLES,
    ci_resamples: int = CI_RESAMPLES,
    seed: int = DEFAULT_SEED,
) -> str:
    """Score one suite of a run; returns the scoring id.

    With ``scoring_id=None`` a new scoring row is created (and, with ``make_current``, becomes the run's
    only current scoring). With an existing ``scoring_id`` this suite is appended to it (refused if the
    suite is already in it, or if the judge id differs). All writes happen in one transaction.
    """
    preflight = _run_preflight(conn, run_id)
    calls = load_calls(conn, run_id, suite)
    outputs = load_item_outputs(conn, run_id, suite, pack)
    res = compute_suite_score(
        run_id, suite, pack, suite_scorer, outputs, calls, preflight, n_resamples, ci_resamples, seed
    )
    ji = suite_scorer.judge_info()
    with db.tx(conn):
        if scoring_id is None:
            scoring_id = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO scorings (id, run_id, judge_id, judge_prompt_sha, scorer_version, created_at,"
                " current) VALUES (?, ?, ?, ?, ?, ?, 0)",
                (
                    scoring_id,
                    run_id,
                    ji.judge_id,
                    _join_suite_map({suite: ji.prompt_sha}) if ji.prompt_sha else None,
                    _join_suite_map({suite: suite_scorer.scorer_version}),
                    db.now(),
                ),
            )
        else:
            row = conn.execute("SELECT * FROM scorings WHERE id = ?", (scoring_id,)).fetchone()
            if row is None or row["run_id"] != run_id:
                raise ValueError(f"scoring {scoring_id} is not a scoring of run {run_id}")
            versions = parse_suite_map(row["scorer_version"])
            if suite in versions:
                raise ValueError(f"scoring {scoring_id} already holds suite {suite}")
            if row["judge_id"] and ji.judge_id and row["judge_id"] != ji.judge_id:
                raise ValueError(f"judge id {ji.judge_id} differs from the scoring's {row['judge_id']}")
            versions[suite] = suite_scorer.scorer_version
            shas = parse_suite_map(row["judge_prompt_sha"])
            if ji.prompt_sha:
                shas[suite] = ji.prompt_sha
            conn.execute(
                "UPDATE scorings SET scorer_version = ?, judge_prompt_sha = ?, judge_id = ? WHERE id = ?",
                (
                    _join_suite_map(versions),
                    _join_suite_map(shas) if shas else None,
                    row["judge_id"] or ji.judge_id,
                    scoring_id,
                ),
            )
        _write_suite(conn, scoring_id, suite, pack.manifest, res)
        if make_current:
            _set_current(conn, run_id, scoring_id)
    return scoring_id


def _write_suite(
    conn: sqlite3.Connection, scoring_id: str, suite: str, manifest: Manifest, res: SuiteScore
) -> None:
    conn.executemany(
        "INSERT INTO item_results (scoring_id, suite, item_id, unit_id, language, topic, family, metrics,"
        " judge, score) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                scoring_id,
                suite,
                u.item_id,
                u.unit_id,
                u.language,
                u.topic,
                u.family,
                db.dumps(u.metrics if u.cluster_id is None else {**u.metrics, META_CLUSTER: u.cluster_id}),
                db.dumps(u.judge) if u.judge is not None else None,
                u.score,
            )
            for u in sorted(res.units, key=lambda u: u.unit_id)
        ],
    )
    rows: list[tuple[Any, ...]] = []
    for mid, by_lang in res.metrics.items():
        for lang, (v, lo, hi, n) in by_lang.items():
            rows.append((scoring_id, suite, lang, mid, v, lo, hi, n))
    if res.canary is not None:
        acc, lo, hi, n, _ = res.canary
        rows.append((scoring_id, suite, "all", META_CANARY, acc, lo, hi, n))
    if res.canary_unanswered is not None:
        counts = {META_CANARY_UNANSWERED: _canary_totals(res.canary_unanswered)}
        counts |= {f"{META_CANARY_UNANSWERED}:{k}": v for k, v in res.canary_unanswered.items()}
        for mid, (missing, asked) in counts.items():
            rows.append((scoring_id, suite, "all", mid, float(missing), None, None, asked))
    for iid, count in disqualifiers(res.issues).items():
        rows.append((scoring_id, suite, "all", META_DISQ + iid, float(count), None, None, count))
    for key, meta in (("noise_floor", META_NOISE), ("mdd", META_MDD)):
        for lang, (v, lo, hi) in _calibration_value(manifest.calibration, key).items():
            rows.append((scoring_id, suite, lang, meta, v, lo, hi, None))
    if manifest.calibration.get("by_language_calibrated") is False:
        rows.append((scoring_id, suite, "all", META_LANG_UNCAL, 1.0, None, None, None))
    if manifest.calibration.get("noise_floor_provisional") is True:
        rows.append((scoring_id, suite, "all", META_FLOOR_PROV, 1.0, None, None, None))
    det = manifest.calibration.get("detects_at")
    if isinstance(det, int | float) and not isinstance(det, bool):
        rows.append((scoring_id, suite, "all", META_DETECTS, float(det), None, None, None))
    rows.append(
        (
            scoring_id,
            suite,
            "all",
            META_CALIB,
            float(calibration_fingerprint(manifest.calibration)),
            None,
            None,
            None,
        )
    )
    if res.drift:
        rows.append((scoring_id, suite, "all", META_DRIFT, float(len(res.drift)), None, None, len(res.drift)))
    for lang, mid, v, lo, hi, n in res.reserved:
        rows.append((scoring_id, suite, lang, mid, v, lo, hi, n))
    conn.executemany(
        "INSERT INTO run_metrics (scoring_id, suite, language, metric, value, ci_lo, ci_hi, n)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.executemany(
        "INSERT INTO issues (scoring_id, suite, issue_id, severity, count, rates, examples)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (scoring_id, suite, r.issue_id, r.severity, r.count, db.dumps(r.rates), db.dumps(r.examples))
            for r in res.issues
            if r.count > 0
        ],
    )


def _set_current(conn: sqlite3.Connection, run_id: str, scoring_id: str) -> None:
    conn.execute("UPDATE scorings SET current = (id = ?) WHERE run_id = ?", (scoring_id, run_id))


def set_current(conn: sqlite3.Connection, run_id: str, scoring_id: str) -> None:
    """Make ``scoring_id`` the run's only current scoring (old scorings are kept)."""
    with db.tx(conn):
        row = conn.execute("SELECT run_id FROM scorings WHERE id = ?", (scoring_id,)).fetchone()
        if row is None or row["run_id"] != run_id:
            raise ValueError(f"scoring {scoring_id} is not a scoring of run {run_id}")
        _set_current(conn, run_id, scoring_id)


def rescore(
    conn: sqlite3.Connection,
    run_id: str,
    scorers: Mapping[str, tuple[Pack, SuiteScorer]],
    **kw: Any,
) -> str:
    """Re-score every given suite into ONE new scoring, made current only once all suites are in.

    This is the "re-score with current judge" command (DESIGN §7.2): the stored calls are re-used; only
    the suite scorers (and their judge, through its cache) run again.
    """
    order = [s for s in SUITES if s in scorers]
    if not order:
        raise ValueError("no suite to rescore")
    sid: str | None = None
    for s in order:
        pack, scorer = scorers[s]
        sid = score_run(conn, run_id, s, pack, scorer, scoring_id=sid, make_current=False, **kw)
    assert sid is not None
    set_current(conn, run_id, sid)
    return sid


# ---------------------------------------------------------------------------------------------- readers


def current_scoring(conn: sqlite3.Connection, run_id: str) -> str | None:
    row = conn.execute(
        "SELECT id FROM scorings WHERE run_id = ? AND current = 1 ORDER BY created_at DESC LIMIT 1", (run_id,)
    ).fetchone()
    return row["id"] if row else None


def resolve_scoring(conn: sqlite3.Connection, run_id: str, scoring: str = "current") -> str:
    """``"current"`` or an explicit id -> a scoring id of the run (``KeyError`` if none)."""
    if scoring == "current":
        sid = current_scoring(conn, run_id)
        if sid is None:
            raise KeyError(f"run {run_id} has no current scoring")
        return sid
    row = conn.execute("SELECT run_id FROM scorings WHERE id = ?", (scoring,)).fetchone()
    if row is None or row["run_id"] != run_id:
        raise KeyError(f"scoring {scoring} is not a scoring of run {run_id}")
    return scoring


def unit_scores(
    conn: sqlite3.Connection, scoring_id: str, suite: str, language: str = "all"
) -> dict[str, float]:
    """``{unit_id: score}`` (scored units only) for one suite, optionally one language."""
    q = "SELECT unit_id, score FROM item_results WHERE scoring_id = ? AND suite = ? AND score IS NOT NULL"
    args: list[Any] = [scoring_id, suite]
    if language != "all":
        q += " AND language = ?"
        args.append(language)
    return {r["unit_id"]: float(r["score"]) for r in conn.execute(q, args)}


def unit_clusters(
    conn: sqlite3.Connection, scoring_id: str, suite: str, language: str = "all"
) -> dict[str, str]:
    """``{unit_id: cluster}`` of the units that carry a persisted ``_cluster`` (empty: unclustered)."""
    q = "SELECT unit_id, metrics FROM item_results WHERE scoring_id = ? AND suite = ?"
    args: list[Any] = [scoring_id, suite]
    if language != "all":
        q += " AND language = ?"
        args.append(language)
    out: dict[str, str] = {}
    for r in conn.execute(q, args):
        c = json.loads(r["metrics"] or "{}").get(META_CLUSTER)
        if isinstance(c, str):
            out[r["unit_id"]] = c
    return out


def _canary_totals(unanswered: Unanswered) -> tuple[int, int]:
    return sum(m for m, _ in unanswered.values()), sum(n for _, n in unanswered.values())


def canary_unanswered(conn: sqlite3.Connection, scoring_id: str) -> dict[str, dict[str, tuple[int, int]]]:
    """``{suite: {defect kind: (without a judgement, asked)}}``; a suite without the rows is left out (a
    scoring stored before the count existed)."""
    out: dict[str, dict[str, tuple[int, int]]] = {}
    for r in conn.execute(
        "SELECT suite, metric, value, n FROM run_metrics WHERE scoring_id = ? AND substr(metric, 1, ?) = ?"
        " ORDER BY metric",
        (scoring_id, len(META_CANARY_UNANSWERED), META_CANARY_UNANSWERED),
    ):
        kinds = out.setdefault(r["suite"], {})
        if r["metric"] != META_CANARY_UNANSWERED:
            kinds[r["metric"][len(META_CANARY_UNANSWERED) + 1 :]] = (int(r["value"]), int(r["n"]))
    return out


def output_tokens(calls: Iterable[Mapping[str, Any]]) -> int | None:
    """The completion tokens of the calls; None ("not reported") when an answered call states none, so a
    serve that does not count its streamed answers never reads as one that wrote nothing."""
    total = 0
    for c in calls:
        n = c.get("completion_tokens")
        if isinstance(n, int) and not isinstance(n, bool):
            total += n
        elif not c.get("error") and c.get("status_code") == 200:
            return None
    return total


def sum_reported(values: Iterable[Any]) -> float | None:
    """The sum, or None when one part of it was not reported."""
    vs = list(values)
    return None if any(v is None for v in vs) else float(sum(vs))


def scoring_header(conn: sqlite3.Connection, scoring_id: str) -> dict[str, Any]:
    """The results ``scoring`` block, minus ``judge_locality`` (a pack-manifest fact the API adds)."""
    row = conn.execute("SELECT * FROM scorings WHERE id = ?", (scoring_id,)).fetchone()
    if row is None:
        raise KeyError(scoring_id)
    canary: dict[str, Any] = {}
    unanswered = canary_unanswered(conn, scoring_id)
    for r in conn.execute(
        "SELECT suite, value, ci_lo, ci_hi, n FROM run_metrics WHERE scoring_id = ? AND metric = ?",
        (scoring_id, META_CANARY),
    ):
        kinds = unanswered.get(r["suite"])
        missing, asked = _canary_totals(kinds) if kinds is not None else (None, None)
        canary[r["suite"]] = {
            "acc": r["value"],
            "lo": r["ci_lo"],
            "hi": r["ci_hi"],
            "n": r["n"],
            "reliable": is_reliable(r["n"] or 0, r["ci_lo"], kinds),
            "unanswered": missing,  # None = not counted (an older scoring)
            "asked": asked,
            "short_kinds": short_kinds(kinds) if kinds is not None else [],
        }
    drift = {
        r["suite"]: int(r["value"])
        for r in conn.execute(
            "SELECT suite, value FROM run_metrics WHERE scoring_id = ? AND metric = ?",
            (scoring_id, META_DRIFT),
        )
    }
    return {
        "id": row["id"],
        "judge_id": row["judge_id"],
        "scorer_version": row["scorer_version"],
        "judge_canary": canary,
        "judge_drift": drift,
    }


def uses_judge(suite: str) -> bool:
    return any(m.judge for m in SUITES[suite].metrics)


def unit_counts(conn: sqlite3.Connection, scoring_id: str, suite: str) -> dict[str, dict[str, int]]:
    """``{lang: {"judged", "total"}}`` (``all`` included): units with a score, of all units of the suite. In a
    judged suite a unit without a score is one that needed a judgement and has no usable one; a failed or
    empty delivery needs none (it scores 0) and counts as judged."""
    out = {
        r["language"]: {"judged": int(r["judged"]), "total": int(r["total"])}
        for r in conn.execute(
            "SELECT language, count(score) AS judged, count(*) AS total FROM item_results"
            " WHERE scoring_id = ? AND suite = ? GROUP BY language ORDER BY language",
            (scoring_id, suite),
        )
    }
    out["all"] = {k: sum(v[k] for v in out.values()) for k in ("judged", "total")}
    return out


def scoring_suites(conn: sqlite3.Connection, scoring_id: str) -> list[str]:
    row = conn.execute("SELECT scorer_version FROM scorings WHERE id = ?", (scoring_id,)).fetchone()
    return list(parse_suite_map(row["scorer_version"])) if row else []


def suite_results(conn: sqlite3.Connection, scoring_id: str, suite: str) -> dict[str, Any]:
    """The results ``suites.<suite>`` block minus ``trust`` / ``deviations`` (pack + run facts the API
    adds): ``{headline, disqualifiers, metrics, issues, units}``; ``units`` = :func:`unit_counts`, None for a
    suite without a judge."""
    headline_id = SUITES[suite].headline
    metrics: dict[str, dict[str, dict[str, Any]]] = {}
    noise: dict[str, float] = {}
    mdd: dict[str, float] = {}
    disq: list[str] = []
    for r in conn.execute(
        "SELECT language, metric, value, ci_lo, ci_hi, n FROM run_metrics WHERE scoring_id = ? AND suite = ?",
        (scoring_id, suite),
    ):
        m = r["metric"]
        if m == META_NOISE:
            noise[r["language"]] = r["value"]
        elif m == META_MDD:
            mdd[r["language"]] = r["value"]
        elif m.startswith(META_DISQ):
            disq.append(m[len(META_DISQ) :])
        elif not m.startswith("_"):
            metrics.setdefault(m, {})[r["language"]] = {
                "value": r["value"],
                "ci_lo": r["ci_lo"],
                "ci_hi": r["ci_hi"],
                "n": r["n"],
            }
    h = metrics.get(headline_id, {}).get("all", {})
    headline: dict[str, Any] = {"value": h.get("value"), "ci_lo": h.get("ci_lo"), "ci_hi": h.get("ci_hi")}
    if "all" in mdd:
        headline["mdd"] = mdd["all"]
    if "all" in noise:
        headline["noise_floor"] = noise["all"]
        if "floor_provisional" in calibration_flags(conn, scoring_id, suite):
            headline["noise_floor_provisional"] = True
    order = {i.id: k for k, i in enumerate(SUITES[suite].issues)}
    issues = [
        {
            "issue_id": r["issue_id"],
            "severity": r["severity"],
            "count": r["count"],
            "rates": json.loads(r["rates"]),
            "examples": json.loads(r["examples"]),
        }
        for r in conn.execute(
            "SELECT * FROM issues WHERE scoring_id = ? AND suite = ?", (scoring_id, suite)
        ).fetchall()
    ]
    issues.sort(key=lambda x: order.get(x["issue_id"], 999))
    return {
        "headline": headline,
        "disqualifiers": sorted(disq),
        "metrics": {k: metrics[k] for k in sorted(metrics)},
        "issues": issues,
        "units": unit_counts(conn, scoring_id, suite) if uses_judge(suite) else None,
    }


def calibration_fingerprint(cal: Mapping[str, Any]) -> int:
    """48-bit prefix of sha256 over the canonical JSON of a pack calibration (exact in a REAL column)."""
    raw = json.dumps(cal or {}, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return int(hashlib.sha256(raw).hexdigest()[:12], 16)


def calibration_flags(conn: sqlite3.Connection, scoring_id: str, suite: str) -> dict[str, float]:
    """``{"lang_uncalibrated"?: 1.0, "floor_provisional"?: 1.0, "detects_at"?: x}`` as the scoring recorded
    them from the pack."""
    names = {
        META_LANG_UNCAL: "lang_uncalibrated",
        META_FLOOR_PROV: "floor_provisional",
        META_DETECTS: "detects_at",
    }
    return {
        names[r["metric"]]: float(r["value"])
        for r in conn.execute(
            "SELECT metric, value FROM run_metrics"
            " WHERE scoring_id = ? AND suite = ? AND metric IN (?, ?, ?)",
            (scoring_id, suite, *names),
        )
    }


def calibration_sha(conn: sqlite3.Connection, scoring_id: str, suite: str) -> int | None:
    """The calibration fingerprint a scoring applied (None for scorings older than the row)."""
    r = conn.execute(
        "SELECT value FROM run_metrics WHERE scoring_id = ? AND suite = ? AND metric = ?",
        (scoring_id, suite, META_CALIB),
    ).fetchone()
    return None if r is None else int(r["value"])


def calibration_of(conn: sqlite3.Connection, scoring_id: str, suite: str) -> dict[str, dict[str, float]]:
    """``{"noise_floor": {lang: v}, "mdd": {lang: v}}`` as copied into the scoring."""
    out: dict[str, dict[str, float]] = {"noise_floor": {}, "mdd": {}}
    for r in conn.execute(
        "SELECT language, metric, value FROM run_metrics"
        " WHERE scoring_id = ? AND suite = ? AND metric IN (?, ?)",
        (scoring_id, suite, META_NOISE, META_MDD),
    ):
        out["noise_floor" if r["metric"] == META_NOISE else "mdd"][r["language"]] = r["value"]
    return out


def disqualifier_counts(conn: sqlite3.Connection, scoring_id: str, suite: str) -> dict[str, int]:
    return {
        r["metric"][len(META_DISQ) :]: int(r["value"])
        for r in conn.execute(
            "SELECT metric, value FROM run_metrics"
            " WHERE scoring_id = ? AND suite = ? AND substr(metric, 1, ?) = ?",
            (scoring_id, suite, len(META_DISQ), META_DISQ),
        )
    }
