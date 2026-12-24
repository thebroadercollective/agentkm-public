"""E7 / OI-238 — ``ingest.outlier``: the "different document" detector.

**The owner's focus scenario, and the reason this engine exists:** a plane that has worked for
months is fed a document that is "different" in an unexpected way and struggles. Nothing in the
system notices that today — the job succeeds, the claims land, the pages regenerate, and the
only signal is a shape that does not look like the rest of the corpus.

**Five axes in v1 (design §5 delta 4, BINDING):** claims/chunk, 0-claim chunk share, advisory
share, extract retry count, OCR runaway/near-blank markers. Citation-lint share (page-scoped,
so per-document it is ill-defined) and parse-fallback usage (nothing persists it) are DROPPED
from v1 — adding a write-time marker for either is its own D-IMPL-191-reviewed change.

**Robust baselines, never mean/sd.** These counts are heavily skewed: one 400-page textbook
would drag a mean far enough to hide everything else. Median and MAD, with the 1.4826 scale
factor that makes MAD a consistent estimator of σ for a normal distribution, and bounds at
``median ± k·1.4826·MAD``.

**Zero-dispersion axes disable themselves.** When the MAD is 0 the scale falls back to the mean
absolute deviation (see :func:`robust_bounds` for why that fallback is load-bearing rather than
decorative); when BOTH are 0 the series is genuinely constant, the axis cannot discriminate, and
it flags nothing. Retries and OCR markers are 0 for most documents, so this is the common case
on those two axes — and the quiet direction is the correct one for a v1 detector whose
thresholds have not yet had their D-IMPL-191 demonstration.
"""

from __future__ import annotations

import statistics
from typing import Any

from sqlalchemy import text

from km.health.context import HealthContext
from km.health.types import OK, UNKNOWN, WARN, AxisReading, CheckResult, OutlierFinding

__all__ = ["AXES", "check_ingest_outlier", "mad", "mean_ad", "robust_bounds"]

#: The five v1 axes, in render order.
AXES: tuple[str, ...] = (
    "claims_per_chunk",
    "zero_claim_chunk_share",
    "advisory_share",
    "extract_retries",
    "ocr_marker_regions",
)

#: MAD -> σ scale factor for a normal distribution.
_MAD_SCALE = 1.4826
#: MeanAD -> σ scale factor (Iglewicz-Hoaglin), used ONLY when the MAD is exactly zero.
_MEANAD_SCALE = 1.253314

#: Region quarantine codes the OCR axis counts. These are the codes `km.ingest.ocr` writes for
#: the two OI-121 conditions; the class vocabulary itself lives in the degradations registry.
_OCR_CODES = ("OCR_RUNAWAY", "OCR_NEAR_BLANK")

_POPULATION_SQL = text(
    "SELECT doc_id, filename, source_type::text AS source_type, ingested_at"
    "  FROM km.documents"
    " WHERE status IN ('active', 'degraded')"
    " ORDER BY ingested_at DESC, doc_id"
    " LIMIT :n"
)

#: OI-323 / D-IMPL-272: drop markers are not chunks of the document's PROSE — counting them
#: inflates the per-document chunk count the outlier bands are read against (one live html
#: document carries 1,593).
_CHUNKS_SQL = text(
    "SELECT doc_id, count(*) AS n FROM km.chunks"
    " WHERE doc_id = ANY(:ids) AND NOT graphic_dropped GROUP BY doc_id"
)

_CLAIMS_SQL = text(
    "SELECT doc_id, count(*) AS n, count(*) FILTER (WHERE advisory) AS n_adv"
    "  FROM km.claims WHERE doc_id = ANY(:ids) GROUP BY doc_id"
)

_ZERO_CLAIM_CHUNKS_SQL = text(
    "SELECT c.doc_id, count(*) AS n FROM km.chunks c"
    " WHERE c.doc_id = ANY(:ids) AND NOT c.graphic_dropped"
    "   AND NOT EXISTS (SELECT 1 FROM km.claims cl WHERE cl.chunk_id = c.chunk_id)"
    " GROUP BY c.doc_id"
)

_OCR_REGIONS_SQL = text(
    "SELECT doc_id, count(*) AS n FROM km.doc_regions"
    " WHERE doc_id = ANY(:ids) AND quarantine_code = ANY(:codes)"
    " GROUP BY doc_id"
)

#: ⚠ The COALESCE expression is VERBATIM from ``jobs_dedupe_uniq`` and must stay that way
#: (design §5 delta 4): ``km.jobs`` has NO plain ``doc_id`` index, so a bare ``doc_id = :d``
#: sequentially scans the queue once per document. Written this way the lookup rides the unique
#: index. This is the one axis that is a per-document loop, and it is bounded by
#: ``outlier_max_docs``.
#: Plan OUTAGE Row 2: the CHARGED count (attempts - outage_requeues) — free outage re-queues are not
#: retries, and counting claims would flag healthy documents after every outage.
_EXTRACT_RETRIES_SQL = text(
    "SELECT COALESCE(max(attempts - outage_requeues), 0) AS n FROM km.jobs"
    " WHERE stage = 'extract'"
    "   AND COALESCE(doc_id, '00000000-0000-0000-0000-000000000000'::uuid) = :d"
)


def mad(values: list[float]) -> float:
    """Median absolute deviation. ``0.0`` for fewer than two values."""
    if len(values) < 2:
        return 0.0
    med = statistics.median(values)
    return float(statistics.median([abs(v - med) for v in values]))


def mean_ad(values: list[float]) -> float:
    """Mean absolute deviation about the median. The MAD's fallback, not its replacement."""
    if len(values) < 2:
        return 0.0
    med = statistics.median(values)
    return float(sum(abs(v - med) for v in values) / len(values))


def robust_bounds(values: list[float], k: float) -> tuple[float, float, float]:
    """``(median, mad, half_width)`` with bounds at ``median ± k·scale``.

    ``scale`` is ``1.4826·MAD`` — MAD's consistency constant for a normal distribution — with
    the Iglewicz–Hoaglin fallback to ``1.2533·MeanAD`` **when the MAD is exactly zero**.

    That fallback is load-bearing, not a flourish. The corpus these axes measure is mostly
    uniform on most of them: eleven documents at 2.0 claims/chunk and one at 0.0 gives a MAD of
    exactly 0, and a bare-MAD detector would then be BLIND to precisely the case it exists to
    catch — the one document that is different. The mean absolute deviation is still robust
    enough here (it is taken about the median and the corpus is bounded at
    ``outlier_max_docs``) and it is nonzero whenever anything at all varies.

    Only a genuinely CONSTANT series (both estimators zero — e.g. every document with zero OCR
    markers) yields a zero half-width, which the caller reads as "this axis cannot discriminate
    on this corpus" rather than "everything is an outlier".
    """
    if not values:
        return 0.0, 0.0, 0.0
    med = float(statistics.median(values))
    dispersion = mad(values)
    scale = _MAD_SCALE * dispersion if dispersion > 0.0 else _MEANAD_SCALE * mean_ad(values)
    return med, dispersion, k * scale


def _axis_values(ctx: HealthContext, docs: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Per-document readings on all five axes. Four set-based queries + one bounded loop."""
    ids = [d["doc_id"] for d in docs]
    conn = ctx.conn
    chunks = {r["doc_id"]: int(r["n"]) for r in conn.execute(_CHUNKS_SQL, {"ids": ids}).mappings()}
    claims = {
        r["doc_id"]: (int(r["n"]), int(r["n_adv"]))
        for r in conn.execute(_CLAIMS_SQL, {"ids": ids}).mappings()
    }
    zero_chunks = {
        r["doc_id"]: int(r["n"])
        for r in conn.execute(_ZERO_CLAIM_CHUNKS_SQL, {"ids": ids}).mappings()
    }
    ocr = {
        r["doc_id"]: int(r["n"])
        for r in conn.execute(_OCR_REGIONS_SQL, {"ids": ids, "codes": list(_OCR_CODES)}).mappings()
    }

    out: dict[str, dict[str, float]] = {}
    for doc in docs:
        doc_id = doc["doc_id"]
        n_chunks = chunks.get(doc_id, 0)
        n_claims, n_adv = claims.get(doc_id, (0, 0))
        retries = int(conn.execute(_EXTRACT_RETRIES_SQL, {"d": doc_id}).scalar() or 0)
        out[str(doc_id)] = {
            "claims_per_chunk": (n_claims / n_chunks) if n_chunks else 0.0,
            "zero_claim_chunk_share": (zero_chunks.get(doc_id, 0) / n_chunks) if n_chunks else 0.0,
            "advisory_share": (n_adv / n_claims) if n_claims else 0.0,
            "extract_retries": float(retries),
            "ocr_marker_regions": float(ocr.get(doc_id, 0)),
        }
    return out


def check_ingest_outlier(ctx: HealthContext) -> tuple[CheckResult, list[OutlierFinding], list[str]]:
    """Score documents against a robust corpus baseline.

    Returns ``(check_result, findings, scored_doc_ids)``. ``scored_doc_ids`` is what lets the
    alert store clear a standing outlier honestly: a document that was not looked at this run
    is not a document that recovered.

    The POPULATION (which defines the baseline) is the newest ``outlier_max_docs`` documents;
    the SCORED set is those ingested since the last snapshot — the whole corpus on the first
    run, per the design. Scoring a document against a baseline it is itself in is deliberate at
    this corpus size: excluding it would make the baseline depend on which document is being
    judged, and with a median/MAD estimator one member's contribution is negligible.
    """
    ctx.bound()
    t = ctx.thresholds
    docs = [
        dict(r) for r in ctx.conn.execute(_POPULATION_SQL, {"n": t.outlier_max_docs}).mappings()
    ]
    if len(docs) < t.outlier_min_docs:
        return (
            CheckResult(
                check_id="ingest.outlier",
                plane="pipeline",
                status=UNKNOWN,
                measured={"population": len(docs), "min_docs": t.outlier_min_docs},
                evidence="km.documents (active/degraded, newest first) — too few documents for a "
                "median/MAD baseline",
                detail=f"{len(docs)} documents — need {t.outlier_min_docs} for a baseline",
            ),
            [],
            [],
        )

    readings = _axis_values(ctx, docs)
    baselines: dict[str, dict[str, float]] = {}
    for axis in AXES:
        values = [readings[str(d["doc_id"])][axis] for d in docs]
        med, dispersion, half = robust_bounds(values, t.outlier_mad_k)
        baselines[axis] = {
            "median": med,
            "mad": dispersion,
            "lo": med - half,
            "hi": med + half,
            # A zero half-width means BOTH robust estimators found no variation at all, so
            # the axis cannot discriminate on this corpus. Carried as data so a reader can see
            # WHY an axis never fires rather than assuming it is clean.
            "usable": bool(half > 0.0),
        }

    since = ctx.previous_generated_at
    scored = [
        d
        for d in docs
        if since is None or d["ingested_at"] is None or _aware(d["ingested_at"]) > since
    ]

    findings: list[OutlierFinding] = []
    for doc in scored:
        reading = readings[str(doc["doc_id"])]
        axes = []
        for axis in AXES:
            base = baselines[axis]
            value = reading[axis]
            beyond = bool(base["usable"] and (value < base["lo"] or value > base["hi"]))
            axes.append(
                AxisReading(
                    axis=axis,
                    value=value,
                    median=base["median"],
                    mad=base["mad"],
                    lo=base["lo"],
                    hi=base["hi"],
                    beyond=beyond,
                )
            )
        if sum(1 for a in axes if a.beyond) >= t.outlier_min_axes:
            findings.append(
                OutlierFinding(
                    doc_id=str(doc["doc_id"]),
                    filename=str(doc["filename"]),
                    source_type=str(doc["source_type"]),
                    axes=axes,
                )
            )

    if findings:
        status, detail = (
            WARN,
            f"{len(scored)} document(s) scored against a {len(docs)}-document baseline; "
            f"{len(findings)} beyond bounds on ≥{t.outlier_min_axes} axes",
        )
    elif not scored:
        # NOTHING WAS INGESTED SINCE THE LAST SNAPSHOT, so nothing was scored — and a check
        # that scored nothing has not found the corpus clean. Reading OK here would also make
        # the roll-up FLAP: it would clear on every quiet run and re-alert on the next drain,
        # burning an alert/clear pair per cycle for no information. UNKNOWN neither alerts nor
        # clears, which is exactly right.
        status, detail = (
            UNKNOWN,
            f"no documents ingested since the last snapshot — nothing scored "
            f"(baseline: {len(docs)} documents)",
        )
    else:
        status, detail = (
            OK,
            f"{len(scored)} document(s) scored against a {len(docs)}-document baseline; "
            "none beyond bounds",
        )
    return (
        CheckResult(
            check_id="ingest.outlier",
            plane="pipeline",
            status=status,
            measured={
                "population": len(docs),
                "scored": len(scored),
                "n_outliers": len(findings),
                "mad_k": t.outlier_mad_k,
                "min_axes": t.outlier_min_axes,
                "baselines": baselines,
                "outliers": [
                    {"doc_id": f.doc_id, "filename": f.filename, "axes": f.beyond_axes}
                    for f in findings[:20]
                ],
            },
            evidence="km.chunks / km.claims / km.doc_regions grouped by doc_id (all via their "
            "doc_id indexes) + km.jobs stage='extract' through the jobs_dedupe_uniq COALESCE "
            "expression; robust median/MAD baseline stored with the snapshot",
            undo_hint="quarantine_rerun" if findings else None,
            detail=detail,
        ),
        findings,
        [str(d["doc_id"]) for d in scored],
    )


def _aware(ts: Any) -> Any:
    """Normalise a timestamp to tz-aware UTC so the "since the last snapshot" comparison
    cannot raise on a naive value read back out of JSON."""
    import datetime as _dt

    if isinstance(ts, _dt.datetime) and ts.tzinfo is None:
        return ts.replace(tzinfo=_dt.UTC)
    return ts
