"""OI-118 residual — the `km-rerank` cache-family re-review, as a runnable probe.

WHY THIS EXISTS. OI-118 root-caused the embedding slot corruption to LiteLLM's
`_combine_cached_embedding_response_with_api_result`, which merges cached and freshly-computed
vectors BY LIST POSITION (litellm#20456/#22659). The owner half of the fix — response caching
DISABLED plus a Redis FLUSH — was executed for `km-embed-*` **and** `km-rerank`. What was
never done is the CONFIRMATION for rerank: `km-rerank` was down for the whole run campaign,
so nobody has ever exercised its cache family with a live endpoint. OI-118's registry row
records that residual explicitly: *"the `km-rerank` cache-family re-review before retrieval
bring-up STANDS"*.

WHY RERANK IS ITS OWN RISK, not a corollary of the embed fix. A rerank request carries a
QUERY plus a DOCUMENT LIST and returns one score per document, addressed by `index`
(`km.common.llm.LLMClient.rerank` maps them back to input order). That is the same
list-shaped, position-addressed response family the embed bug lived in, and it is worse in
one respect: an embedding is a 1024-float object whose corruption a duplicate-hash scan can
detect after the fact, while a rerank score is a bare float. A wrong score is
indistinguishable from a right one downstream — and `[retrieval] tau` is thresholded on
`rerank_score`, so a mis-addressed score silently changes WHICH chunks are cited. There is
no post-hoc detector for that. It has to be probed at bring-up.

WHAT IT PROBES (four independent signatures, all against the gateway):

  R1 replay        identical body sent twice on the PROD arm. A ~instant second response
                   with byte-identical scores means the alias still has response caching on.
                   Informational on its own — caching a deterministic scorer is not itself a
                   bug — but it is the precondition for R2/R3/R4, so a CLEAN R1 (no caching)
                   makes the rest vacuous and says so.
  R2 query-key     same documents, DIFFERENT query. If the scores come back identical, the
                   cache key ignores the query — catastrophic, and the cheapest possible
                   test for it.
  R3 order         the same document SET in a different ORDER. Scores must follow the
                   DOCUMENT, not the slot. A mismatch is the positional-merge signature,
                   transposed to rerank.
  R4 partial       a partially-overlapping document list (the litellm#22659 trigger shape):
                   some documents the alias has already scored for this query, some brand
                   new, at randomised positions. Every overlapping document's score is
                   compared against its reference.

References are established with `{"cache": {"no-cache": true}}` (the OI-57 discipline — a
gateway measurement that does not bust the cache has been silently invalidated twice), and
each reference is taken TWICE so genuine model jitter is measured rather than assumed: the
comparison tolerance is `max(--tol, 2 x observed jitter)`.

READ-ONLY: no database, no repo state, no writes. Documents are nonce-salted so a run never
collides with real corpus cache entries.

WHEN TO RUN: at retrieval bring-up, after `km-rerank` is serving and BEFORE any answer-quality
measurement. Exit code 0 = clean; 1 = an anomaly was found (do not accept the plane); 2 = the
probe could not run (endpoint down / bad config).

    python eval/tools/oi118_rerank_cache_probe.py                  # full, defaults
    python eval/tools/oi118_rerank_cache_probe.py --iterations 20 --json
    python eval/tools/oi118_rerank_cache_probe.py --probes r1,r2   # subset

EXIT CRITERIA at bring-up (all of them):
  * exit 0;
  * R2/R3/R4 report `anomalies: 0`;
  * if R1 reports `cached: true`, the finding is escalated to the owner regardless of R2-R4 —
    response caching on a position-addressed alias is the exact configuration OI-118 exists
    to have removed, and R2-R4 passing today does not bind a future LiteLLM version.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

MODEL = "km-rerank"

#: Realistic bilingual filler — a rerank score over degenerate text is not evidence about
#: rerank scores over corpus text.
RU_DOC = (
    "Рабочее давление насоса по протоколу приёмки составляет {n} МПа; "
    "испытание проводится при температуре {t} °C."
)
EN_DOC = (
    "The pump rated working pressure per the acceptance protocol is {n} MPa, "
    "measured at {t} degrees Celsius."
)
QUERIES = (
    "what is the rated working pressure of the pump",
    "какое рабочее давление насоса по протоколу приёмки",
)

CACHE_BUST: dict[str, Any] = {"cache": {"no-cache": True}}


# --------------------------------------------------------------------------- pure helpers
# Everything below the transport boundary is a pure function so the verdict logic is unit
# testable without an endpoint (tests/unit/eval_tools/test_oi118_rerank_cache_probe.py).


@dataclass
class Finding:
    probe: str
    kind: str
    detail: dict[str, Any] = field(default_factory=dict)


def compare_scores(
    reference: dict[str, float], observed: dict[str, float], tol: float
) -> list[dict[str, Any]]:
    """Per-document score mismatches beyond ``tol``.

    Keys are DOCUMENT TEXTS, never positions — that is the whole point: a positional merge
    shows up as "document d's score arrived attached to document e".
    """
    out: list[dict[str, Any]] = []
    for doc, ref in reference.items():
        if doc not in observed:
            continue
        got = observed[doc]
        if abs(got - ref) > tol:
            out.append({"document": doc[:80], "reference": ref, "observed": got})
    return out


def jitter_of(a: dict[str, float], b: dict[str, float]) -> float:
    """Largest per-document disagreement between two no-cache reference passes."""
    return max((abs(a[k] - b[k]) for k in a if k in b), default=0.0)


def effective_tolerance(floor: float, jitter: float) -> float:
    """Comparison tolerance: the floor, or twice the MEASURED jitter, whichever is larger.

    Measured, not assumed (invariant 5). A rerank cross-encoder under batching is not
    guaranteed bit-identical across differing batch shapes, and calling that non-determinism
    a cache bug would be the mirror of the E4 endpoint-parity error (a byte-diff gate that
    was invalid for a non-batch-invariant model)."""
    return max(float(floor), 2.0 * float(jitter))


def verdict(findings: list[Finding], *, cached: bool | None) -> tuple[int, str]:
    """(exit_code, one-line verdict). Anomalies fail; observed caching escalates."""
    anomalies = [f for f in findings if f.kind != "info"]
    if anomalies:
        kinds = sorted({f"{f.probe}:{f.kind}" for f in anomalies})
        return 1, f"ANOMALY — {len(anomalies)} finding(s): {', '.join(kinds)}"
    if cached:
        return 1, (
            "NO ANOMALY, but km-rerank response caching is still ON — escalate to the owner "
            "(OI-118: caching on a position-addressed alias is the configuration being removed)"
        )
    if cached is None:
        return 2, "INCONCLUSIVE — the replay probe did not run, so caching state is unknown"
    return 0, "CLEAN — no caching observed and no scoring anomaly on any probe"


def build_documents(nonce: str, n: int) -> list[str]:
    """Distinct, nonce-salted, bilingual document texts."""
    out: list[str] = []
    for i in range(n):
        tmpl = RU_DOC if i % 2 else EN_DOC
        out.append(f"[{nonce}-{i:03d}] " + tmpl.format(n=round(1.0 + i * 0.37, 2), t=15 + i))
    return out


# ------------------------------------------------------------------------------ transport


class RerankProbe:
    """Thin `/rerank` caller. Deliberately does NOT reuse `km.common.llm.LLMClient`: this
    probe must control the cache directive per request and must see raw headers/latency,
    which the production client (correctly) abstracts away."""

    def __init__(self, base_url: str, api_key: str, *, timeout_s: float, model: str = MODEL):
        # LiteLLM's JinaAI-style rerank route lives at the GATEWAY ROOT, not /v1 (D-IMPL-14).
        self.root = base_url.rstrip("/").removesuffix("/v1")
        self.model = model
        self.client = httpx.Client(
            timeout=httpx.Timeout(timeout_s, connect=10.0),
            headers={"Authorization": f"Bearer {api_key}"},
        )

    def close(self) -> None:
        self.client.close()

    def score(
        self, query: str, documents: list[str], *, no_cache: bool
    ) -> tuple[dict[str, float], float, dict[str, str]]:
        """Return ({document: score}, elapsed_s, response headers). Raises on a bad response."""
        body: dict[str, Any] = {"model": self.model, "query": query, "documents": documents}
        if no_cache:
            body.update(CACHE_BUST)
        t0 = time.perf_counter()
        resp = self.client.post(f"{self.root}/rerank", json=body)
        elapsed = time.perf_counter() - t0
        resp.raise_for_status()
        payload = resp.json()
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list) or len(results) != len(documents):
            raise RuntimeError(f"expected {len(documents)} results, got {results!r}")
        scored: dict[str, float] = {}
        for item in results:
            idx = item["index"]
            if not isinstance(idx, int) or not 0 <= idx < len(documents):
                raise RuntimeError(f"bad rerank index {idx!r}")
            scored[documents[idx]] = float(item["relevance_score"])
        if len(scored) != len(documents):
            raise RuntimeError("duplicate rerank indices in response")
        return scored, elapsed, {k.lower(): v for k, v in resp.headers.items()}


# --------------------------------------------------------------------------------- probes


def run_probes(
    probe: RerankProbe,
    *,
    docs: list[str],
    tol_floor: float,
    replay_speedup: float,
    rng: random.Random,
) -> tuple[list[Finding], bool | None, dict[str, Any]]:
    """Run R1-R4. Returns (findings, caching_observed, report)."""
    findings: list[Finding] = []
    report: dict[str, Any] = {}
    query = QUERIES[0]

    # Reference: two no-cache passes over the full list -> scores + measured jitter.
    ref_a, _, _ = probe.score(query, docs, no_cache=True)
    ref_b, _, _ = probe.score(query, docs, no_cache=True)
    jitter = jitter_of(ref_a, ref_b)
    tol = effective_tolerance(tol_floor, jitter)
    report["reference"] = {"n_documents": len(docs), "jitter": jitter, "tolerance": tol}

    # R1 — replay on the PROD arm (no cache directive).
    first, t_first, _h1 = probe.score(query, docs, no_cache=False)
    second, t_second, h2 = probe.score(query, docs, no_cache=False)
    cached_header = any(k.startswith("x-litellm-cache") for k in h2)
    fast_replay = t_first > 0 and (t_second < t_first / replay_speedup)
    identical = compare_scores(first, second, 0.0) == []
    cached = bool(cached_header or (fast_replay and identical))
    report["r1_replay"] = {
        "first_s": round(t_first, 4),
        "second_s": round(t_second, 4),
        "cache_header": cached_header,
        "identical_scores": identical,
        "cached": cached,
    }
    if cached:
        findings.append(
            Finding("r1_replay", "info", {"note": "response caching appears ACTIVE on km-rerank"})
        )
    mismatch = compare_scores(ref_a, first, tol)
    if mismatch:
        findings.append(Finding("r1_replay", "prod_arm_diverges_from_nocache", {"docs": mismatch}))

    # R2 — same documents, DIFFERENT query. Identical scores => the key ignores the query.
    other, _, _ = probe.score(QUERIES[1], docs, no_cache=False)
    same_as_first = compare_scores(first, other, 0.0) == []
    report["r2_query_key"] = {"identical_to_other_query": same_as_first}
    if same_as_first:
        findings.append(Finding("r2_query_key", "cache_key_ignores_query", {"query_b": QUERIES[1]}))

    # R3 — same SET, different ORDER. Scores must follow the document, not the slot.
    shuffled = list(docs)
    rng.shuffle(shuffled)
    reordered, _, _ = probe.score(query, shuffled, no_cache=False)
    r3 = compare_scores(ref_a, reordered, tol)
    report["r3_order"] = {"anomalies": len(r3)}
    if r3:
        findings.append(Finding("r3_order", "score_follows_position_not_document", {"docs": r3}))

    # R4 — partial overlap (the litellm#22659 trigger shape): half seen, half brand new,
    # randomised positions.
    half = max(1, len(docs) // 2)
    fresh = build_documents(uuid.uuid4().hex[:8], half)
    mixed = docs[:half] + fresh
    rng.shuffle(mixed)
    partial, _, _ = probe.score(query, mixed, no_cache=False)
    overlap_ref = {d: ref_a[d] for d in docs[:half]}
    r4 = compare_scores(overlap_ref, partial, tol)
    report["r4_partial"] = {"n_seen": half, "n_fresh": len(fresh), "anomalies": len(r4)}
    if r4:
        findings.append(Finding("r4_partial", "partial_hit_slot_wrong", {"docs": r4}))

    return findings, cached, report


# ----------------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--base-url", default=os.environ.get("KM_LLM_BASE_URL", ""))
    ap.add_argument("--api-key", default=os.environ.get("KM_LLM_API_KEY", ""))
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--documents", type=int, default=12, help="documents per rerank request")
    ap.add_argument("--iterations", type=int, default=5, help="independent probe rounds")
    ap.add_argument("--tol", type=float, default=1e-6, help="score-comparison tolerance FLOOR")
    ap.add_argument(
        "--replay-speedup",
        type=float,
        default=10.0,
        help="second-response speedup factor treated as a cache replay",
    )
    ap.add_argument("--timeout", type=float, default=300.0, help="per-request read timeout (s)")
    ap.add_argument("--seed", type=int, default=20260807)
    ap.add_argument("--json", action="store_true", help="emit the full report as JSON")
    args = ap.parse_args(argv)

    if not args.base_url or not args.api_key:
        print(
            "FATAL: KM_LLM_BASE_URL / KM_LLM_API_KEY not set "
            "(`set -a; . /etc/km/env; set +a`), and no --base-url/--api-key given",
            file=sys.stderr,
        )
        return 2

    rng = random.Random(args.seed)
    probe = RerankProbe(args.base_url, args.api_key, timeout_s=args.timeout, model=args.model)
    all_findings: list[Finding] = []
    rounds: list[dict[str, Any]] = []
    cached_any: bool | None = None
    try:
        for i in range(args.iterations):
            docs = build_documents(f"{uuid.uuid4().hex[:8]}r{i}", args.documents)
            try:
                findings, cached, report = run_probes(
                    probe,
                    docs=docs,
                    tol_floor=args.tol,
                    replay_speedup=args.replay_speedup,
                    rng=rng,
                )
            except (httpx.HTTPError, RuntimeError, KeyError, TypeError) as exc:
                print(f"FATAL round {i}: {type(exc).__name__}: {exc}", file=sys.stderr)
                return 2
            all_findings.extend(findings)
            rounds.append({"round": i, **report})
            cached_any = cached if cached_any is None else (cached_any or cached)
    finally:
        probe.close()

    code, line = verdict(all_findings, cached=cached_any)
    out = {
        "model": args.model,
        "iterations": args.iterations,
        "documents_per_request": args.documents,
        "caching_observed": cached_any,
        "verdict": line,
        "exit_code": code,
        "findings": [{"probe": f.probe, "kind": f.kind, "detail": f.detail} for f in all_findings],
        "rounds": rounds,
    }
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"oi118 km-rerank cache probe — {args.model}, {args.iterations} round(s)")
        for r in rounds:
            print(
                f"  round {r['round']}: jitter={r['reference']['jitter']:.3g} "
                f"tol={r['reference']['tolerance']:.3g} "
                f"cached={r['r1_replay']['cached']} "
                f"r3={r['r3_order']['anomalies']} r4={r['r4_partial']['anomalies']}"
            )
        for f in all_findings:
            print(f"  [{f.kind}] {f.probe}: {json.dumps(f.detail, ensure_ascii=False)[:300]}")
        print(f"  VERDICT: {line}")
    return code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
