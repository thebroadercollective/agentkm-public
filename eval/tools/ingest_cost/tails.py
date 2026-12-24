"""Census D — the two tails the wave plan names: ``contradict`` and ``regen_pages``.

**contradict is a MODEL-CALL stage on a shared engine, and its pair count is not a function of
the document's own claim count.** ``km.claims.contradict`` expands ``entity_set_E(doc)`` one hop
across the WHOLE corpus, so the pairs a document produces depend on the cluster/group sizes at the
moment it ran — i.e. on drain ORDER — not on ``claims_per_document``. A duration-versus-claims²
fit would therefore "confirm" C(n,2) on volume alone, which is exactly the kind of criterion the
construct-validity rule forbids (more sensitive to the harness than to the thing measured).

So this module regresses contradict duration on the **PERSISTED** covariates the stage itself
wrote into its ``contradict.run`` audit ref and reports:

* the PLANE half: the **SUM** of this stage's request latencies from census C — not
  ``count × median``, which under-reads a right-skewed tail and is kept only as the pre-registered
  contrast (see :func:`contradict_reading`);
* the CPU half: the residual duration after the plane half is subtracted;
* whether the rationale cap FIRED, because a fired cap truncates the very quantity being fitted.

⚠ **Two things the audit ref does NOT carry**, verified at ``contradict.py:1697-1729``: a
``doc_id`` (so the per-document join is a TIMESTAMP join — the row is written inside the stage
transaction, so its ``ts`` lands within a second of the job's commit — with its tolerance and its
unmatched count reported), and ``rationale_calls`` itself (only ``rationale_calls_capped``; the
counter stays on the in-memory ``ContradictStats``). The plane half is therefore an AGGREGATE
built from census C, and the reading names which source it used.

**regen_pages is a PLANE stage**, not a pool-4 CPU tail: page rendering calls the LLM under the
single ``[extraction].endpoint``. Its ceiling is therefore
``min(regen-only share of the drain, engine-headroom share)`` with BOTH numbers stated, and its
per-document figure is a derivation (its jobs carry a NULL ``doc_id``).

The fit is ordinary least squares with an intercept, solved by Gaussian elimination on the normal
equations — a dozen lines, no new dependency, and every covariate named in the output. It is a
DESCRIPTIVE fit inside a diagnostic: no threshold, no verdict.
"""

from __future__ import annotations

from typing import Any

#: `rationale_calls` is NOT in the audit ref (only `rationale_calls_capped`), so the
#: specified fit uses the three covariates that ARE persisted.
COVARIATES = ("candidate_rows", "entity_count", "tensions_inserted")


def _solve(a: list[list[float]], b: list[float]) -> list[float] | None:
    """Gaussian elimination with partial pivoting. Returns None for a singular system."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-12:
            return None
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(n):
            if r == col:
                continue
            factor = m[r][col] / m[col][col]
            for c in range(col, n + 1):
                m[r][c] -= factor * m[col][c]
    return [m[i][n] / m[i][i] for i in range(n)]


def ols(rows: list[dict[str, Any]], *, y: str, xs: tuple[str, ...]) -> dict[str, Any]:
    """Least squares of ``y`` on ``xs`` with an intercept. Descriptive only."""
    data = [r for r in rows if r.get(y) is not None and all(r.get(x) is not None for x in xs)]
    k = len(xs) + 1
    if len(data) <= k:
        return {"n": len(data), "fitted": False, "reason": "not enough complete rows"}
    design = [[1.0] + [float(r[x]) for x in xs] for r in data]
    target = [float(r[y]) for r in data]
    ata = [[sum(row[i] * row[j] for row in design) for j in range(k)] for i in range(k)]
    atb = [sum(row[i] * t for row, t in zip(design, target, strict=True)) for i in range(k)]
    beta = _solve(ata, atb)
    if beta is None:
        return {"n": len(data), "fitted": False, "reason": "singular design matrix"}
    pred = [sum(b * v for b, v in zip(beta, row, strict=True)) for row in design]
    mean = sum(target) / len(target)
    ss_res = sum((t - p) ** 2 for t, p in zip(target, pred, strict=True))
    ss_tot = sum((t - mean) ** 2 for t in target)
    return {
        "n": len(data),
        "fitted": True,
        "y": y,
        "covariates": list(xs),
        "intercept": beta[0],
        "coefficients": dict(zip(xs, beta[1:], strict=True)),
        "r2": (1 - ss_res / ss_tot) if ss_tot else None,
        "residual_sum_ms": ss_res**0.5,
    }


def contradict_reading(
    rows: list[dict[str, Any]],
    *,
    rationale_latency_p50_ms: float,
    drain_wall_ms: int,
    aggregate_plane_requests: int | None = None,
    aggregate_plane_request_ms: float | None = None,
) -> dict[str, Any]:
    """The contradict tail: plane half, CPU half, the cap, and the two fits side by side.

    ``rows`` are the per-document join of census B's contradict duration with the ``contradict.run``
    covariates (and, where available, the document's claim count — carried ONLY so the naive
    claims² fit can be shown beside the specified one, never as the model).

    ⚠ ``rationale_calls`` is **not persisted** in the audit ref (only ``rationale_calls_capped``
    is), so the plane half cannot be built per document. ``aggregate_plane_requests`` — census C's
    contradict request count — is used instead, and the reading says which one it used.
    """
    total_dur = sum(float(r.get("dur_ms") or 0) for r in rows)
    per_doc_calls = sum(int(r["rationale_calls"] or 0) for r in rows if r.get("rationale_calls"))
    total_calls = per_doc_calls or int(aggregate_plane_requests or 0)
    calls_source = "per-document audit ref" if per_doc_calls else "census C aggregate request count"
    capped = sum(1 for r in rows if r.get("rationale_calls_capped"))
    # ⚠ CORRECTED during execution. The plan pre-registered `rationale_calls × latency_p50`, and
    # that form UNDER-READS a right-skewed tail (p90 4,160 ms against a p50 of 2,398 and a max of
    # 300,163): it put the plane half at 81.3 % of the stage and invented a 9.3 %-of-drain "CPU
    # residual" that does not exist. Census C already froze the SUM of this stage's request
    # latencies, `_make_rationale` is the stage's only LLM call and the stage runs on one worker,
    # so the sum IS the plane half — and it reads 99.5 % of the stage. The median form is kept and
    # printed as the pre-registered contrast, never as the reading.
    median_form_ms = total_calls * rationale_latency_p50_ms
    plane_ms = (
        float(aggregate_plane_request_ms)
        if aggregate_plane_request_ms is not None
        else median_form_ms
    )
    plane_source = (
        "census C request-latency SUM for stage=contradict (the reading)"
        if aggregate_plane_request_ms is not None
        else "median × n (the pre-registered form — no sum available)"
    )
    cpu_ms = max(total_dur - plane_ms, 0.0)
    naive = ols(
        [
            {**r, "claims_sq": (float(r["claims"]) ** 2 if r.get("claims") is not None else None)}
            for r in rows
        ],
        y="dur_ms",
        xs=("claims_sq",),
    )
    return {
        "n_documents": len(rows),
        "total_duration_ms": total_dur,
        "rationale_calls_total": total_calls,
        "rationale_calls_source": calls_source,
        "rationale_calls_capped_documents": capped,
        "rationale_latency_p50_ms": rationale_latency_p50_ms,
        "plane_half_source": plane_source,
        "plane_half_median_form_ms": median_form_ms,
        "plane_half_median_form_share_of_stage": (
            round(median_form_ms / total_dur, 6) if total_dur else None
        ),
        "plane_half_ms": plane_ms,
        "cpu_half_ms": cpu_ms,
        "plane_share_of_stage": round(plane_ms / total_dur, 6) if total_dur else None,
        "plane_share_of_drain": round(plane_ms / drain_wall_ms, 6) if drain_wall_ms else None,
        "cpu_share_of_drain": round(cpu_ms / drain_wall_ms, 6) if drain_wall_ms else None,
        "specified_fit": ols(rows, y="dur_ms", xs=COVARIATES),
        "naive_claims_squared_fit_for_contrast": naive,
        "note": (
            "The naive fit is printed ONLY to show what it would have claimed: contradict's pairs "
            "come from a 1-hop entity expansion across the corpus, so duration ~ claims² tracks "
            "volume and drain ORDER, not the pairing mechanism."
        ),
    }


def regen_reading(
    *,
    regen_only_wall_ms: int,
    drain_wall_ms: int,
    regen_request_seconds: float,
    engine_capacity_seconds: float,
    n_jobs: int,
    n_documents: int,
) -> dict[str, Any]:
    """The regen_pages tail: BOTH ceiling terms, and the per-document derivation."""
    regen_only = regen_only_wall_ms / drain_wall_ms if drain_wall_ms else None
    headroom = (
        (regen_request_seconds / engine_capacity_seconds) if engine_capacity_seconds else None
    )
    ceiling = (
        min(x for x in (regen_only, headroom) if x is not None)
        if (regen_only or headroom)
        else None
    )
    return {
        "jobs": n_jobs,
        "jobs_per_document_derived": round(n_jobs / n_documents, 2) if n_documents else None,
        "regen_only_wall_ms": regen_only_wall_ms,
        "regen_only_share_of_drain": round(regen_only, 6) if regen_only is not None else None,
        "regen_request_seconds": regen_request_seconds,
        "engine_capacity_seconds": engine_capacity_seconds,
        "engine_headroom_share": round(headroom, 6) if headroom is not None else None,
        "ceiling_share_of_drain": round(ceiling, 6) if ceiling is not None else None,
        "note": (
            "regen_pages is a PLANE stage (page rendering calls the LLM under "
            "[extraction].endpoint), so pool = 4 is NOT its bound; the ceiling is the smaller of "
            "the regen-only drain share and the engine-headroom share. Its jobs carry a NULL "
            "doc_id, so jobs-per-document is a corpus-average DERIVATION."
        ),
    }


def regen_only_wall_ms(drain_curve: list[tuple[str, int]], last_non_regen_finish: str) -> int:
    """Milliseconds between the last non-regen finish and the drain's end, from I4's curve."""
    if not drain_curve:
        return 0
    end = drain_curve[-1][0]
    import datetime as _dt

    def parse(ts: str) -> _dt.datetime:
        return _dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))

    return max(int((parse(end) - parse(last_non_regen_finish)).total_seconds() * 1000), 0)
