"""Single-stream decode-throughput benchmark for the km-* generation models (OI-21).

Why this exists
---------------
OI-21 tracks a ~2x serving-side decode regression: the 2026-07-09 placement A/B
(D-IMPL-17) measured ~96 tok/s (gpu-node-3, km-generate) and ~95 tok/s (gpu-node-4:8001,
the extract endpoint) single-stream, uncontended. On 2026-07-11 ad-hoc probes around
the Wave-4 live E2E measured ~50 tok/s (gpu-node-3) and ~23 tok/s *effective* (gpu-node-4).
The A/B harness was throwaway and never committed, so there was no reusable way
to re-measure. This is that tool.

⚠ OI-434 (2026-09-20): the split described below is HISTORY. The owner re-served extraction
as ONE tensor-parallel engine (km-extract-1) spanning BOTH GPUs at --max-num-seqs 16 and
RETIRED km-extract-2; nothing answers on that alias, so `--models km-extract-2` is a 4xx at
the gateway, not a benchmark. Everything from here to the end of this docstring describes the
two-engine era these reference numbers were taken in.

Since those measurements, the single km-extract endpoint has been SPLIT
(docs/model-mapping.md): km-extract-1 co-resident with km-generate on one GPU and
km-extract-2 co-resident with km-ocr on the other (gpu-node-3/gpu-node-4 in the Spark era;
gpu-host-gpu-a/-gpu-b since the 2026-08-16 relocation — same pairings). The
historical extract numbers above were measured on the old gpu-node-4 placement — now
km-extract-2's host — and are carried onto both descendants in REFERENCE, relabeled by
host. The default run below benches km-extract-1 (the default extraction endpoint).

The 07-11 numbers were captured *around a full-corpus E2E*, where the extract endpoint
(then gpu-node-4:8001) and km-ocr (gpu-node-4:8005) — two vLLM engines on the same Spark B —
run concurrently, and extraction runs up to 4 streams (M32). So the gpu-node-4
"~23 tok/s effective" is a *contended* number, not a clean single-stream decode
rate. Under the current mapping that km-ocr co-residency is km-extract-2's; km-extract-1
instead shares its GPU with km-generate. This benchmark isolates the variable OI-21 is
actually about: single-stream **decode** throughput, measured cleanly.

Method (mirrors the D-IMPL-17 rigor controls, adapted to the gateway path)
--------------------------------------------------------------------------
* Goes through the LiteLLM gateway using the stable km-* names (the production
  boundary; NFR-1). D-IMPL-41 already proved the gateway adds no measurable
  overhead (direct-vLLM 50.1 vs gateway 50.3 tok/s), so this stays authentic
  while remaining runnable without model-plane (master-key) access.
* Bypasses the LiteLLM Redis response cache with the request-body
  ``cache: {no-cache: true}`` (the ``Cache-Control`` header does NOT work —
  D-IMPL-17 op-note).
* Defeats vLLM's KV **prefix** cache with a unique nonce as the leading bytes of
  every request.
* **Separates prefill from decode** by streaming and timestamping token frames:
  ``decode_tps = (completion_tokens - 1) / (t_last_frame - t_first_frame)`` — the
  decode rate excluding prefill, which is exactly what a GPU-clock / power-state /
  vLLM-version regression moves. It uses the authoritative ``usage`` token count,
  not the frame count, so it stays correct when the server batches several tokens
  per SSE frame. TTFT (prefill) is reported separately, never mixed in.
* Counts BOTH ``delta.content`` and ``delta.reasoning_content`` as decode tokens,
  so a reasoning model in thinking mode (which streams tokens as
  ``reasoning_content``) is measured correctly instead of reporting zero frames.
  The reasoning-token count is surfaced in the report. ``--debug-raw`` dumps the
  first raw SSE deltas per model when a stream's shape is unexpected.
* Warms up (CUDA-graph capture / weight paging / clock boost) before timing.
* ``ignore_eos`` + fixed ``max_tokens`` make each sample emit a known token count
  so the run duration is bounded (~3-5 min for both endpoints at either speed).

Run it with NOTHING else hitting the km-* endpoints (stop km workers/scheduler,
no OCR, no other bench) — that is what makes it a clean single-stream number and
rules out the km-ocr / 4-stream concurrency confound.

Usage
-----
    source .venv/bin/activate
    python -m km.evalx.decode_bench                 # both km-extract-1 + km-generate
    python -m km.evalx.decode_bench --models km-extract-1
    python -m km.evalx.decode_bench --models km-extract-2  # gpu-node-4 (km-ocr co-resident)
    python -m km.evalx.decode_bench --max-tokens 512 --samples 5 --warmup 2
    python -m km.evalx.decode_bench --concurrency 4 # step-6: contended (owner)

Config (base URL + key) is read from the real gateway config via
``km.common.config.load_config`` (process env > /etc/km/env > km.toml).
"""

from __future__ import annotations

import argparse
import json
import statistics
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import httpx

from km.common.config import load_config

# Reference points for interpreting a run, from the addendum (do not edit lightly).
# The old km-extract @ gpu-node-4:8001 — the placement the 07-09/07-11 numbers were measured
# on — is now SPLIT per docs/model-mapping.md: km-extract-1 @ gpu-node-3:8001 (co-resident with
# km-generate on Spark A) and km-extract-2 @ gpu-node-4:8001 (co-resident with km-ocr on Spark B).
# The historical extract numbers are carried onto BOTH descendants, relabeled by host.
# ⚠ 2026-08-16: all endpoints relocated to gpu-host.local (two GPUs, per-GPU arbitration —
# docs/model-mapping.md). The "host" fields below record the Spark-era MEASUREMENT placement
# and are deliberately unchanged: these tok/s references characterize that hardware and do
# NOT forecast gpu-host — re-benchmark before using them as a current baseline.
# ⚠ km-extract-2's row is a HISTORICAL measurement record (OI-434 retired the engine on
# 2026-09-20). It is kept because it is what was measured; it is not a benchable alias.
REFERENCE = {
    "km-generate": {"host": "gpu-node-3:8001", "ab_2026_07_09": 96, "e2e_2026_07_11": 50},
    "km-extract-1": {"host": "gpu-node-3:8001", "ab_2026_07_09": 95, "e2e_2026_07_11": 23},
    "km-extract-2": {"host": "gpu-node-4:8001", "ab_2026_07_09": 95, "e2e_2026_07_11": 23},
}
DEFAULT_MODELS = ["km-extract-1", "km-generate"]

# A neutral, long-form prompt: decode rate is content-insensitive, but we want a
# realistic token mix (not degenerate repetition) and enough prefill to make TTFT
# meaningful. temperature 0.0 mirrors the production generate/extract setting.
SYSTEM_PROMPT = "You are a precise technical writer. Write thorough, well-structured prose."
USER_PROMPT = (
    "Write a detailed, multi-section technical explanation of how a write-ahead "
    "log (WAL) provides crash recovery and durability in a relational database: "
    "the log record structure, the flush/fsync discipline, checkpointing, and "
    "recovery via redo and undo. Be exhaustive and keep writing until the topic "
    "is fully covered."
)

#: Filler used to pad the prompt to a production-realistic context length. Prose, not
#: repetition, so the token mix stays representative; the pad is appended AFTER the
#: leading nonce so the vLLM prefix cache still misses on every request.
_PAD_SENTENCE = (
    "The subsystem records each state transition in an append-only journal so that a "
    "crash at any point can be reconciled against the last durable checkpoint without "
    "losing an acknowledged write or replaying one twice. "
)

#: Chars-per-token estimate for padding only. The AUTHORITATIVE prompt size is the
#: ``usage.prompt_tokens`` the server returns, which the report prints — so a wrong
#: estimate here changes the pad length, never the reported number.
_PAD_CHARS_PER_TOKEN = 4.0


def build_padding(target_tokens: int, *, chars_per_token: float = _PAD_CHARS_PER_TOKEN) -> str:
    """Filler text of approximately ``target_tokens`` tokens (empty at <= 0).

    WHY this exists: the stock ~150-token prompt makes every decode figure optimistic.
    Decode slows as the KV context grows, and production extraction sends ~8K tokens
    (prompt head + 4 chunks), so a bench at 150 tokens does not describe the regime the
    caps are derived for. Owner directive 2026-07-26: prefill/decode ratio must be
    realistic or the conclusion is wrong.
    """
    if target_tokens <= 0:
        return ""
    target_chars = int(target_tokens * chars_per_token)
    reps = -(-target_chars // len(_PAD_SENTENCE))  # ceil
    return (_PAD_SENTENCE * reps)[:target_chars]


def build_body(
    *,
    model: str,
    max_tokens: int,
    temperature: float,
    ignore_eos: bool,
    prompt_tokens: int | None = None,
    nonce: str | None = None,
) -> dict:
    """The request body for one bench sample. Pure, so it is unit-testable.

    The nonce stays the LEADING bytes of the user message: that is what defeats the
    vLLM prefix cache. Padding is appended after it — padding first would give every
    request a shared cacheable prefix and collapse TTFT into meaninglessness.
    ``cache: {"no-cache": true}`` separately defeats the LiteLLM response cache (OI-57).
    """
    nonce = nonce or uuid.uuid4().hex
    user = f"[req {nonce}] {USER_PROMPT}"
    if prompt_tokens:
        already = len(user) / _PAD_CHARS_PER_TOKEN
        user = f"{user}\n\n{build_padding(int(max(0, prompt_tokens - already)))}"
    body: dict = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": True,
        "stream_options": {"include_usage": True},
        "cache": {"no-cache": True},  # bypass LiteLLM Redis cache (body, not header)
    }
    if ignore_eos:
        body["ignore_eos"] = True  # vLLM extension: emit exactly max_tokens
    return body


def validate_bench_params(*, concurrency: int, samples: int) -> None:
    """Reject parameter sets that cannot produce the concurrency they claim.

    ``ThreadPoolExecutor(max_workers=C).map(fn, range(S))`` submits S tasks, so with
    S < C only S requests are ever in flight — and the run is still REPORTED as conc-C.
    That silent mislabeling is how the former `km.toml [extraction.endpoint_min_decode_tps]`
    map (retired 2026-07-26 for the scalar `min_decode_tps`) acquired 23.9 / 10.0 tok/s
    "at conc-8" from what were conc-5 measurements (`--samples` defaults to 5).
    Fail loudly instead.
    """
    if concurrency > 1 and samples < concurrency:
        raise ValueError(
            f"samples ({samples}) must be >= concurrency ({concurrency}): only {samples} "
            f"requests would ever be in flight, and the result would be recorded as "
            f"conc-{concurrency}. Use --samples >= {concurrency} (2-3x for a steady window)."
        )


@dataclass(frozen=True)
class DecodeStats:
    """Per-request result. All *_s in seconds, *_tps in tokens/second."""

    n_frames: int
    completion_tokens: int
    frame_usage_mismatch: bool  # usage token count disagrees with frame count > 2%
    ttft_s: float | None  # prefill: send -> first token
    decode_tps: float | None  # inter-token decode rate (prefill excluded)
    e2e_tps: float | None  # completion_tokens / (send -> last token)
    total_s: float | None  # send -> last token
    finish_reason: str | None = None
    n_reasoning_frames: int = 0  # frames that arrived as delta.reasoning_content (thinking)
    prompt_tokens: int | None = None  # authoritative context size from usage (not estimated)


def token_piece(delta: dict | None) -> tuple[str | None, bool]:
    """Extract the token text from a streamed OpenAI delta -> (text, is_reasoning).

    A reasoning model in thinking mode (e.g. Qwen3 with thinking enabled) streams
    its decode tokens as ``delta.reasoning_content`` rather than ``delta.content``;
    both are genuine decode tokens for a throughput measurement, so BOTH are timed.
    The leading ``{"role": "assistant", "content": ""}`` frame has empty content and
    yields ``(None, _)``. Returns ``(None, False)`` for any delta with no token.
    """
    if not delta:
        return None, False
    content = delta.get("content")
    if content:
        return content, False
    reasoning = delta.get("reasoning_content")
    if reasoning:
        return reasoning, True
    return None, False


def compute_stats(
    *,
    send_t: float,
    frame_ts: list[float],
    completion_tokens: int | None,
    finish_reason: str | None = None,
    n_reasoning_frames: int = 0,
) -> DecodeStats:
    """Pure tok/s arithmetic from a request send time and per-token frame timestamps.

    ``frame_ts`` are the monotonic timestamps (same clock as ``send_t``) of each
    token-bearing SSE frame, in arrival order, counting both ``content`` and
    ``reasoning_content`` (see ``token_piece``). The decode rate is the standard
    ``(tokens - 1) / (t_last_frame - t_first_frame)`` — prefill/TTFT is structurally
    excluded — where ``tokens`` is the **authoritative** ``completion_tokens`` from
    the stream's ``usage`` frame (frame count is only the fallback when usage is
    absent). Using the token count, not the frame count, is what makes the rate
    correct when the server **batches multiple tokens per SSE frame** (frames <
    tokens); ``frame_usage_mismatch`` records that batching. ``n_reasoning_frames``
    records how many frames were thinking tokens (informational).
    """
    n_frames = len(frame_ts)
    tokens = completion_tokens if completion_tokens is not None else n_frames
    # Not an error: many vLLM builds emit >1 token per SSE frame. We flag it because
    # it means the decode rate MUST come from `tokens`, not `n_frames` (done below).
    mismatch = (
        completion_tokens is not None
        and n_frames > 0
        and abs(completion_tokens - n_frames) > max(2, 0.02 * completion_tokens)
    )

    if n_frames == 0:
        return DecodeStats(
            0, tokens, False, None, None, None, None, finish_reason, n_reasoning_frames
        )

    ttft = frame_ts[0] - send_t
    total = frame_ts[-1] - send_t
    decode_window = frame_ts[-1] - frame_ts[0]
    # decode rate over the first->last frame window, using the authoritative token
    # count (robust to multi-token frames). Needs >=2 frames for a window AND >=2
    # tokens for an interval.
    decode_tps = (
        (tokens - 1) / decode_window
        if n_frames >= 2 and tokens >= 2 and decode_window > 0
        else None
    )
    e2e_tps = tokens / total if total > 0 else None
    return DecodeStats(
        n_frames,
        tokens,
        mismatch,
        ttft,
        decode_tps,
        e2e_tps,
        total,
        finish_reason,
        n_reasoning_frames,
    )


def aggregate(samples: list[DecodeStats]) -> dict:
    """Median/min/max over the timed samples (ignoring any without a decode rate)."""
    decode = [s.decode_tps for s in samples if s.decode_tps is not None]
    ttft = [s.ttft_s for s in samples if s.ttft_s is not None]
    e2e = [s.e2e_tps for s in samples if s.e2e_tps is not None]
    toks = [s.completion_tokens for s in samples]
    out: dict = {"n_samples": len(samples)}
    if decode:
        out["decode_tps_median"] = statistics.median(decode)
        out["decode_tps_min"] = min(decode)
        out["decode_tps_max"] = max(decode)
    if ttft:
        out["ttft_s_median"] = statistics.median(ttft)
    if e2e:
        out["e2e_tps_median"] = statistics.median(e2e)
    if toks:
        out["completion_tokens_median"] = statistics.median(toks)
    prompts = [s.prompt_tokens for s in samples if s.prompt_tokens is not None]
    if prompts:
        out["prompt_tokens_median"] = statistics.median(prompts)
    out["any_frame_usage_mismatch"] = any(s.frame_usage_mismatch for s in samples)
    reasoning = [s.n_reasoning_frames for s in samples]
    if any(reasoning):
        out["reasoning_frames_median"] = statistics.median(reasoning)
    out["no_token_frames"] = all(s.n_frames == 0 for s in samples) if samples else True
    return out


# --------------------------------------------------------------------------- #
# Live streaming driver (needs a reachable gateway; the arithmetic above is the
# unit-tested part).
# --------------------------------------------------------------------------- #


def stream_once(
    client: httpx.Client,
    *,
    base_url: str,
    api_key: str,
    model: str,
    max_tokens: int,
    temperature: float,
    ignore_eos: bool,
    prompt_tokens: int | None = None,
) -> DecodeStats:
    """One single-stream request; timestamps every token frame and reads usage."""
    body = build_body(
        model=model,
        max_tokens=max_tokens,
        temperature=temperature,
        ignore_eos=ignore_eos,
        prompt_tokens=prompt_tokens,
    )
    headers = {"Authorization": f"Bearer {api_key}"}
    url = f"{base_url.rstrip('/')}/chat/completions"

    frame_ts: list[float] = []
    n_reasoning = 0
    completion_tokens: int | None = None
    prompt_tokens_seen: int | None = None
    finish_reason: str | None = None
    send_t = time.perf_counter()
    with client.stream("POST", url, json=body, headers=headers) as resp:
        if resp.status_code >= 400:
            resp.read()  # buffer the error body so _endpoint_error can show it
        resp.raise_for_status()
        for line in resp.iter_lines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[len("data:") :].strip()
            if payload == "[DONE]":
                break
            chunk = json.loads(payload)
            usage = chunk.get("usage")
            if usage and usage.get("completion_tokens") is not None:
                completion_tokens = usage["completion_tokens"]
            if usage and usage.get("prompt_tokens") is not None:
                prompt_tokens_seen = usage["prompt_tokens"]
            choices = chunk.get("choices") or []
            if not choices:
                continue
            if choices[0].get("finish_reason"):
                finish_reason = choices[0]["finish_reason"]
            piece, is_reasoning = token_piece(choices[0].get("delta"))
            if piece:
                frame_ts.append(time.perf_counter())
                if is_reasoning:
                    n_reasoning += 1
    stats = compute_stats(
        send_t=send_t,
        frame_ts=frame_ts,
        completion_tokens=completion_tokens,
        finish_reason=finish_reason,
        n_reasoning_frames=n_reasoning,
    )
    # Stamp the SERVER-REPORTED context size onto the (frozen) result. This is what makes
    # a padded run self-verifying: the report states the real prompt length, so no figure
    # can be recorded against a context length it did not actually run at.
    return replace(stats, prompt_tokens=prompt_tokens_seen)


def debug_dump(
    client: httpx.Client, *, base_url: str, api_key: str, model: str, n: int = 10
) -> None:
    """One request; print the first ``n`` raw SSE delta payloads (streaming-shape triage)."""
    body = {
        "model": model,
        "messages": [{"role": "user", "content": f"[req {uuid.uuid4().hex}] Say a few words."}],
        "max_tokens": 32,
        "temperature": 0.0,
        "stream": True,
        "stream_options": {"include_usage": True},
        "cache": {"no-cache": True},
    }
    headers = {"Authorization": f"Bearer {api_key}"}
    print(f"\n--- {model}: raw SSE (first {n} deltas) ---")
    shown = 0
    with client.stream(
        "POST", f"{base_url.rstrip('/')}/chat/completions", json=body, headers=headers
    ) as resp:
        if resp.status_code >= 400:
            resp.read()  # buffer the error body so _endpoint_error can show it
        resp.raise_for_status()
        for line in resp.iter_lines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[len("data:") :].strip()
            if payload == "[DONE]":
                break
            chunk = json.loads(payload)
            if chunk.get("usage"):
                print(f"  usage: {chunk['usage']}")
            choices = chunk.get("choices") or []
            if choices and shown < n:
                print(
                    f"  delta: {json.dumps(choices[0].get('delta') or {}, ensure_ascii=False)[:200]}"
                )
                shown += 1


def bench_model(
    client: httpx.Client,
    *,
    base_url: str,
    api_key: str,
    model: str,
    max_tokens: int,
    temperature: float,
    samples: int,
    warmup: int,
    concurrency: int,
    ignore_eos: bool,
    debug_raw: bool = False,
    prompt_tokens: int | None = None,
    _stream_once: Callable[..., DecodeStats] | None = None,
) -> tuple[list[DecodeStats], dict]:
    """Warm up, then take `samples` timed measurements at the given concurrency.

    The aggregate carries ``observed_max_concurrency`` — how many requests were ACTUALLY
    in flight at once, measured, not assumed. Every historical figure in this repo was
    recorded under a nominal concurrency it never reached (see ``validate_bench_params``);
    reporting the observed value makes that class of error impossible to repeat silently.

    ``_stream_once`` is a test seam only.
    """
    validate_bench_params(concurrency=concurrency, samples=samples)
    if debug_raw:
        debug_dump(client, base_url=base_url, api_key=api_key, model=model)

    call = _stream_once or stream_once
    lock = threading.Lock()
    live = 0
    observed_max = 0

    def one() -> DecodeStats:
        nonlocal live, observed_max
        with lock:
            live += 1
            observed_max = max(observed_max, live)
        try:
            return call(
                client,
                base_url=base_url,
                api_key=api_key,
                model=model,
                max_tokens=max_tokens,
                temperature=temperature,
                ignore_eos=ignore_eos,
                prompt_tokens=prompt_tokens,
            )
        finally:
            with lock:
                live -= 1

    for _ in range(warmup):
        one()  # discarded: CUDA-graph capture, weight paging, clock boost
    observed_max = 0  # warmup is serial; do not let it define the observed maximum

    if concurrency <= 1:
        results = [one() for _ in range(samples)]
    else:
        from concurrent.futures import ThreadPoolExecutor

        # samples >= concurrency is enforced above, so max_workers is the binding limit
        # and `concurrency` requests really are in flight.
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            results = list(pool.map(lambda _: one(), range(samples)))
    agg = aggregate(results)
    agg["observed_max_concurrency"] = observed_max
    agg["requested_concurrency"] = concurrency
    return results, agg


def _fmt(v: float | int | None, nd: int = 1) -> str:
    """Format a metric, or 'n/a' when it was not measurable (never a bare 'nan')."""
    return f"{v:.{nd}f}" if isinstance(v, int | float) else "n/a"


def _endpoint_error(exc: Exception) -> str:
    """A one-line, actionable message for a gateway/transport failure."""
    if isinstance(exc, httpx.HTTPStatusError):
        try:
            exc.response.read()  # streaming responses aren't buffered at raise time
            body = exc.response.text.strip().replace("\n", " ")
        except Exception:
            body = "(response body unavailable)"
        return f"HTTP {exc.response.status_code} from gateway: {body[:300]}"
    return f"{type(exc).__name__}: {exc}"


def _print_report(model: str, agg: dict) -> None:
    ref = REFERENCE.get(model, {})
    host = ref.get("host", "?")
    med = agg.get("decode_tps_median")
    print(f"\n=== {model}  ({host}) ===")
    print(f"  samples          : {agg['n_samples']}")
    print(
        f"  CONCURRENCY      : requested {agg.get('requested_concurrency')} / "
        f"OBSERVED {agg.get('observed_max_concurrency')} in flight"
    )
    print(f"  prompt tokens    : {_fmt(agg.get('prompt_tokens_median'), 0)} (server-reported)")
    if med is not None:
        print(
            f"  decode tok/s     : median {med:.1f}  "
            f"(min {agg['decode_tps_min']:.1f} / max {agg['decode_tps_max']:.1f})"
        )
    print(f"  TTFT (prefill) s : median {_fmt(agg.get('ttft_s_median'), 2)}")
    print(f"  e2e tok/s        : median {_fmt(agg.get('e2e_tps_median'), 1)}")
    print(f"  tokens/sample    : median {_fmt(agg.get('completion_tokens_median'), 0)}")
    if "reasoning_frames_median" in agg:
        print(
            f"  reasoning tokens : median {_fmt(agg['reasoning_frames_median'], 0)} "
            f"(thinking mode — counted toward decode; disable thinking for a clean answer-rate)"
        )
    if ref:
        print(
            f"  reference        : 07-09 A/B ~{ref['ab_2026_07_09']} tok/s | "
            f"07-11 E2E ~{ref['e2e_2026_07_11']} tok/s"
        )
    if agg.get("no_token_frames"):
        print(
            "  DIAGNOSTIC: zero token frames observed — the stream carried neither "
            "delta.content nor delta.reasoning_content. Run with --debug-raw to dump "
            "the raw SSE and check the model's streaming shape."
        )
    if agg.get("any_frame_usage_mismatch"):
        print(
            "  NOTE: server batches multiple tokens per SSE frame (frames < tokens); "
            "decode rate uses the authoritative usage token count, so it stays correct."
        )


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="OI-21 single-stream decode benchmark")
    ap.add_argument("--models", default=",".join(DEFAULT_MODELS), help="comma-separated km-* names")
    ap.add_argument("--max-tokens", type=int, default=512)
    ap.add_argument("--samples", type=int, default=5)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--concurrency", type=int, default=1, help=">1 = contended (step-6, owner)")
    ap.add_argument(
        "--prompt-tokens",
        type=int,
        default=None,
        help="pad the prompt to ~N tokens (production extract sends ~8000; the stock "
        "prompt is ~150 and flatters decode rate)",
    )
    ap.add_argument("--no-ignore-eos", action="store_true", help="let the model stop naturally")
    ap.add_argument(
        "--debug-raw", action="store_true", help="dump the first raw SSE deltas per model"
    )
    ap.add_argument("--out", default=None, help="write JSON report here")
    args = ap.parse_args(argv)

    cfg = load_config()
    base_url = cfg.llm_base_url
    api_key = cfg.llm_api_key
    if not base_url or not api_key:
        raise SystemExit(
            "KM_LLM_BASE_URL / KM_LLM_API_KEY unset (gateway config). "
            "Ensure /etc/km/env is readable or export them."
        )
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    # read=1900: this bench is the INSTRUMENT that measures the decode floors the
    # extraction output clamp is derived from, so it must outlive the gateway it is
    # measuring through. The LiteLLM gateway timeout is 1800 s; at 600 s the client
    # aborted long before the gateway could, which made the slow (contended, low
    # tok/s) regime literally unmeasurable — the exact regime the clamp cares about.
    # 1900 = 1800 + the same 100 s jitter margin [extraction].llm_read_timeout_s uses.
    timeout = httpx.Timeout(connect=10, read=1900, write=30, pool=10)

    print(
        f"decode bench: models={models} max_tokens={args.max_tokens} "
        f"samples={args.samples} warmup={args.warmup} concurrency={args.concurrency} "
        f"ignore_eos={not args.no_ignore_eos}\n"
        f"gateway={base_url}"
    )
    if args.concurrency > 1:
        print("WARNING: concurrency>1 measures CONTENDED throughput, not the clean baseline.")

    report: dict = {
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "params": {
            "max_tokens": args.max_tokens,
            "samples": args.samples,
            "warmup": args.warmup,
            "temperature": args.temperature,
            "concurrency": args.concurrency,
            "prompt_tokens": args.prompt_tokens,
            "ignore_eos": not args.no_ignore_eos,
            "gateway": base_url,
        },
        "models": {},
    }
    failed: list[str] = []
    with httpx.Client(timeout=timeout) as client:
        for model in models:
            try:
                samples, agg = bench_model(
                    client,
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                    max_tokens=args.max_tokens,
                    temperature=args.temperature,
                    samples=args.samples,
                    warmup=args.warmup,
                    concurrency=args.concurrency,
                    ignore_eos=not args.no_ignore_eos,
                    debug_raw=args.debug_raw,
                    prompt_tokens=args.prompt_tokens,
                )
            except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                print(f"\n=== {model} ===\n  ENDPOINT ERROR: {_endpoint_error(exc)}")
                report["models"][model] = {"error": _endpoint_error(exc)}
                failed.append(model)
                continue
            _print_report(model, agg)
            report["models"][model] = {
                "host": REFERENCE.get(model, {}).get("host"),
                "aggregate": agg,
                "samples": [asdict(s) for s in samples],
            }

    # If both reference models ran single-stream, print the head-to-head (step 5).
    if args.concurrency == 1 and {"km-extract-1", "km-generate"} <= set(report["models"]):
        ex = report["models"]["km-extract-1"].get("aggregate", {}).get("decode_tps_median")
        ge = report["models"]["km-generate"].get("aggregate", {}).get("decode_tps_median")
        if ex and ge:
            delta = (ex - ge) / ge * 100
            print(
                f"\n=== head-to-head (single-stream) ===\n"
                f"  km-extract-1 {ex:.1f} vs km-generate {ge:.1f} tok/s "
                f"-> {delta:+.1f}%\n"
                f"  Same weights, CO-RESIDENT on one GPU (see km.toml [hosts.map]); with no "
                f"concurrent km-* load these should match. A meaningful gap points at "
                f"contention or a model-specific serving difference on the shared GPU."
            )
            report["head_to_head_extract_vs_generate_pct"] = delta

    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2))
        print(f"\nwrote {out}")

    if failed:
        raise SystemExit(
            f"\n{len(failed)} endpoint(s) failed: {', '.join(failed)}. "
            "Is the vLLM serving up for those model names? (A LiteLLM 500 "
            "'Connection error' means the gateway reached but the upstream vLLM did not.)"
        )


if __name__ == "__main__":
    main()
