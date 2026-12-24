"""The recurring-issue engine (DESIGN §6): a detector registry plus the counting rules.

A detector is registered with ``@detector("X-JSON")`` and receives a :class:`DetectorContext` (the
suite, its scored units with deterministic metrics + judge labels, the run's non-superseded call
rows, the preflight report, the per-language headlines and the pack manifest). It returns
:class:`Hit` s. The engine turns hits into one :class:`IssueResult` per registry issue:

- ``count`` = the sum of hit weights ``n``;
- ``rates`` = hits per scored unit, per language (en / ru / zh) and ``all`` (0.0 for a language with
  no unit). Canary units (``metrics["canary"]``) are not in the denominators. A run-level hit with no
  language (e.g. a preflight feature) counts only in ``all``;
- ``examples`` = up to 20 unit ids, distinct, sorted (an item-level hit is shown by its item's first
  unit id in sorted order);
- ``severity`` from the registry, overridable per pack;
- ``fired``: ``count > threshold.count`` (default 0) and, if the pack sets ``threshold.rate``,
  ``rates.all > threshold.rate``. A fired ``critical`` issue disqualifies the run's suite.

Per-pack thresholds live in ``manifest.calibration["issue_thresholds"]``, keyed by issue id; a value is
either a number (a count threshold) or ``{"count"?: int, "rate"?: float, "severity"?: str}``.

Every registry issue has a detector: the common ones (:mod:`kmeval.issues.detectors`) and the three suite
modules (``extract_detectors``, ``generate_detectors``, ``adjudication_detectors``) all register when
``kmeval.issues`` is imported. A stub (``implemented=False``) may be replaced by a later registration, never
an implemented detector.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from kmeval.packs import Manifest
from kmeval.registry import LANGUAGES, SUITES, Severity

if TYPE_CHECKING:
    from kmeval.scoring.core import UnitResult

MAX_EXAMPLES = 20
_SEVERITIES: tuple[Severity, ...] = ("critical", "major", "minor")


@dataclass(frozen=True)
class Hit:
    """One detection. Give ``unit_id`` when known, else ``item_id``; ``language`` overrides both."""

    unit_id: str | None = None
    item_id: str | None = None
    language: str | None = None
    n: int = 1


@dataclass(frozen=True)
class DetectorContext:
    suite: str
    units: Sequence[UnitResult]
    calls: Sequence[Mapping[str, Any]] = ()
    preflight: Mapping[str, Any] | None = None
    headlines: Mapping[str, float | None] = field(default_factory=dict)
    manifest: Manifest | None = None


DetectorFn = Callable[[DetectorContext], list[Hit]]


@dataclass(frozen=True)
class DetectorDef:
    issue_id: str
    fn: DetectorFn
    implemented: bool
    suites: tuple[str, ...]


@dataclass(frozen=True)
class IssueResult:
    issue_id: str
    severity: Severity
    count: int
    rates: dict[str, float]
    examples: list[str]
    fired: bool
    disqualifying: bool
    implemented: bool


_REGISTRY: dict[str, DetectorDef] = {}


def suites_for_issue(issue_id: str) -> tuple[str, ...]:
    return tuple(s.id for s in SUITES.values() if any(i.id == issue_id for i in s.issues))


def detector(issue_id: str, *, implemented: bool = True) -> Callable[[DetectorFn], DetectorFn]:
    """Register ``fn`` as the detector of ``issue_id`` (must be a registry issue id).

    A stub (``implemented=False``) may be replaced by a later registration; an implemented detector
    may not (raises ``ValueError``).
    """
    suites = suites_for_issue(issue_id)
    if not suites:
        raise ValueError(f"{issue_id} is not a registry issue id")

    def wrap(fn: DetectorFn) -> DetectorFn:
        old = _REGISTRY.get(issue_id)
        if old is not None and old.implemented:
            raise ValueError(f"{issue_id} already has an implemented detector")
        _REGISTRY[issue_id] = DetectorDef(issue_id, fn, implemented, suites)
        return fn

    return wrap


def registered() -> dict[str, DetectorDef]:
    """A copy of the detector registry (issue id -> definition)."""
    return dict(_REGISTRY)


def unimplemented() -> list[str]:
    """Issue ids whose detector is still a stub, sorted."""
    return sorted(k for k, d in _REGISTRY.items() if not d.implemented)


# ---------------------------------------------------------------------------------------------- thresholds


@dataclass(frozen=True)
class Threshold:
    count: int = 0
    rate: float | None = None
    severity: Severity | None = None


def thresholds_from(manifest: Manifest | None) -> dict[str, Threshold]:
    """Parse ``calibration.issue_thresholds`` (see module doc); raises ``ValueError`` on a bad entry."""
    raw = (manifest.calibration if manifest else {}).get("issue_thresholds") or {}
    if not isinstance(raw, Mapping):
        raise ValueError("calibration.issue_thresholds must be an object")
    out: dict[str, Threshold] = {}
    for k, v in cast(Mapping[str, Any], raw).items():
        if isinstance(v, bool):
            raise ValueError(f"threshold {k}: a boolean is not a threshold")
        if isinstance(v, int | float):
            out[k] = Threshold(count=int(v))
            continue
        if not isinstance(v, Mapping):
            raise ValueError(f"threshold {k}: number or object expected")
        spec = cast(Mapping[str, Any], v)
        unknown = set(spec) - {"count", "rate", "severity"}
        if unknown:
            raise ValueError(f"threshold {k}: unknown keys {sorted(unknown)}")
        sev = spec.get("severity")
        if sev is not None and sev not in _SEVERITIES:
            raise ValueError(f"threshold {k}: bad severity {sev!r}")
        rate = spec.get("rate")
        out[k] = Threshold(
            count=int(spec.get("count", 0)),
            rate=float(rate) if rate is not None else None,
            severity=cast(Severity | None, sev),
        )
    return out


# ---------------------------------------------------------------------------------------------- engine


def run_detectors(ctx: DetectorContext) -> list[IssueResult]:
    """One :class:`IssueResult` per issue in the suite's registry entry, in registry order."""
    suite = SUITES[ctx.suite]
    thresholds = thresholds_from(ctx.manifest)
    unit_lang = {u.unit_id: u.language for u in ctx.units}
    item_units: dict[str, list[str]] = {}
    item_lang: dict[str, str] = {}
    for u in ctx.units:
        item_units.setdefault(u.item_id, []).append(u.unit_id)
        item_lang.setdefault(u.item_id, u.language)
    # Rate denominators: the MAIN population only. Canary units (``metrics["canary"]`` truthy, e.g. the
    # adjudication safety suite) are a separate sub-suite and never in an issue rate.
    main = [u for u in ctx.units if not u.metrics.get("canary")]
    n_lang = {lang: sum(1 for u in main if u.language == lang) for lang in LANGUAGES}
    n_all = len(main)
    out: list[IssueResult] = []
    for idef in suite.issues:
        d = _REGISTRY.get(idef.id)
        hits = d.fn(ctx) if d is not None else []
        per_lang = dict.fromkeys(LANGUAGES, 0)
        count = 0
        ex: set[str] = set()
        for h in hits:
            if h.n < 0:
                raise ValueError(f"{idef.id}: negative hit weight")
            count += h.n
            lang = h.language
            if lang is None and h.unit_id is not None:
                lang = unit_lang.get(h.unit_id)
            if lang is None and h.item_id is not None:
                lang = item_lang.get(h.item_id)
            if lang in per_lang:
                per_lang[lang] += h.n
            if h.n > 0:
                if h.unit_id is not None:
                    ex.add(h.unit_id)
                elif h.item_id is not None and item_units.get(h.item_id):
                    ex.add(min(item_units[h.item_id]))
        rates = {lang: (per_lang[lang] / n_lang[lang] if n_lang[lang] else 0.0) for lang in LANGUAGES}
        rates["all"] = count / n_all if n_all else 0.0
        th = thresholds.get(idef.id, Threshold())
        severity: Severity = th.severity or idef.severity
        fired = count > th.count and (th.rate is None or rates["all"] > th.rate)
        out.append(
            IssueResult(
                issue_id=idef.id,
                severity=severity,
                count=count,
                rates=rates,
                # every unit for a CRITICAL issue (calibration recounts disqualifiers per unit, review p6r2
                # MINOR-R2-1); the first MAX_EXAMPLES otherwise
                examples=sorted(ex) if severity == "critical" else sorted(ex)[:MAX_EXAMPLES],
                fired=fired,
                disqualifying=fired and severity == "critical",
                implemented=d is not None and d.implemented,
            )
        )
    return out


def disqualifiers(results: Sequence[IssueResult]) -> dict[str, int]:
    """``{issue_id: count}`` of the fired critical issues."""
    return {r.issue_id: r.count for r in results if r.disqualifying}


# ---------------------------------------------------------------------------------------------- call helpers


def call_json(call: Mapping[str, Any], key: str) -> dict[str, Any]:
    """A call row's JSON column (``request`` / ``response``) as a dict ({} when absent/unparseable)."""
    v = call.get(key)
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return {}
    return cast(dict[str, Any], v) if isinstance(v, dict) else {}


def call_message(call: Mapping[str, Any]) -> dict[str, Any]:
    resp = call_json(call, "response")
    try:
        msg = resp["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        return {}
    return cast(dict[str, Any], msg) if isinstance(msg, dict) else {}


def call_content(call: Mapping[str, Any]) -> str:
    c = call_message(call).get("content")
    return c if isinstance(c, str) else ""


def call_reasoning_tokens(call: Mapping[str, Any]) -> int:
    """``reasoning_tokens`` column, else the response's usage.completion_tokens_details.reasoning_tokens."""
    v = call.get("reasoning_tokens")
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    usage = call_json(call, "response").get("usage") or {}
    det = usage.get("completion_tokens_details") if isinstance(usage, dict) else None
    rt = det.get("reasoning_tokens") if isinstance(det, dict) else None
    return int(rt) if isinstance(rt, int | float) and not isinstance(rt, bool) else 0
