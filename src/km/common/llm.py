"""LiteLLM client boundary.

Workers NEVER call vLLM directly — only the stable LiteLLM names (MODEL_NAMES) via this
module (Design §2, NFR-1 locality). Wave 0 provided the config-bound skeleton; Wave 3a
Task 2 adds the request methods (embed / visual-embed / OCR / generate) per D-IMPL-12/13.

The two embedding families are phase-resolved (docs/model-mapping.md): ``embed_texts`` and
``embed_visual_image`` default to ``km-embed-{text,visual}-{ingestion|retrieval}`` via
``embed_text_model`` / ``embed_visual_model`` (the single system phase, no per-call arg).
generate / ocr_page / rerank keep their fixed km-generate / km-ocr / km-rerank names.

Call paths (D-IMPL-12):
- Text embeddings (incl. visual-model TEXT queries): ``POST {KM_LLM_BASE_URL}/embeddings``
  (OpenAI route) with ``{"model": …, "input": …}`` (+ MRL ``dimensions``).
- IMAGE embeddings: ``POST {gateway}/vllm/embeddings`` — LiteLLM's vLLM passthrough
  (the OpenAI embeddings route is input-only and cannot carry an image) — with the
  vLLM-native ``messages`` body and ``dimensions``.
- OCR / generate: ``POST {KM_LLM_BASE_URL}/chat/completions``.

Transport: httpx, 300 s default read timeout (see DEFAULT_TIMEOUT) for NON-generating calls; a
generating call with no caller value waits its alias's gateway timeout + 100 s (R-136-32, see
GENERATING_DEFAULT_MARGIN_S), ×3 TOTAL attempts —
the wave plan's "retries ×3" is deliberately read as 3 total attempts (2 retries,
backoff 1 s then 2 s), mirroring the orchestrator's ``max_attempts = 3`` — with
exponential backoff on 429 / 5xx / timeouts. Non-429 4xx never retries.
"""

from __future__ import annotations

import base64
import contextlib
import difflib
import json
import logging
import math
import mimetypes
import os
import random
import re
import socket
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeGuard

import httpx

from km.common import gateway_ledger
from km.common.bounded_run import WidthReading, default_width
from km.common.call_journal import JOURNAL_ROUTES, REPLAYED, CallJournal, Stored
from km.common.config import (
    DECIDE_ALIAS,
    DECIDE_IDENTITY_SOURCES,
    DECIDE_PIN_BUILD_FIELDS,
    DECIDE_PIN_FIELDS,
    DECIDE_PIN_GATING_FIELDS,
    DECIDE_ROUTE_PATH,
    DECIDE_ROUTE_PREFIX,
    MODEL_NAMES,
    REPO_ROOT,
    Config,
    ConfigError,
    count_tokens,
    decide_engine_cap,
    decide_pin,
    decide_route,
    decide_wire_sha256,
    embed_text_model,
    embed_visual_model,
    get_tokenizer,
    load_config,
)
from km.common.deadline import (
    CEILING_T_HEADER,
    DEADLINE_KIND_HEADER,
    READ_TIMEOUT_HEADER,
    DeadlineOverride,
    DeadlineParams,
    Limits,
    ObserveDeadlineParams,
    derive_limits,
    load_deadline_params,
    load_observe_params,
)
from km.common.degradations.record import exception_detail
from km.common.degradations.record import record as record_degradation
from km.common.logsafe import exc_shape, text_shape, value_shape
from km.common.reasoning import ReasoningTable, intent_fragment, load_reasoning_table
from km.common.reasoning import render as render_reasoning
from km.common.rerank_profiles import (
    BGE_RERANKER_ROOT,
    TOKENIZER_BGE_M3,
    TOKENIZER_QWEN3_RERANKER,
    RerankProfile,
    RerankTemplate,
    template_for,
    tokenizer_path,
)
from km.common.rerank_profiles import REGISTRY as RERANK_REGISTRY
from km.common.timeline import (
    ALIAS_PREFIX,
    UNKNOWN_ENGINE,
    JobUsage,
    load_timeline_policy,
)
from km.common.transient_retry import LATE_MAX_RESENDS, TransientRetry, load_transient_retry
from km.dispatch.client import (
    ClientAborted,
    DispatchContext,
    DispatcherUnavailable,
    DispatchGroupDown,
    EngineNotServed,
    InflightRegistry,
    Ticket,
    acquire,
    job_bound,
    load_params,
    release,
)
from km.dispatch.rates import RateBook
from km.ingest.dots_geometry import MAX_RATIO
from km.orchestrator import stop as _stop

if TYPE_CHECKING:  # the tokenizers wheel is an optional, fetched-at-setup dependency
    from tokenizers import Tokenizer

# --------------------------------------------------------------- OI-750: observe-mode deadlines
#: The load fraction every observe-mode sample is booked at. Observe mode has no engine-load reading (the
#: dispatcher places nothing and counts nothing), so the client's live book is NOT load-gated; the measured
#: consequence (a book fed only light-load samples still leaves the worst full-load call at <= 0.49 of its T on
#: both committed ledgers) is eval/reports/session-136/lanes/oi750/probes/p02_generate_rate.out#RATE-LOADWORSE.
OBSERVE_LOAD_FRAC = 1.0
#: Seconds between two log WARNINGs for the same (alias, suspect) — the degradation row has its own throttle.
OBSERVE_ALERT_LOG_INTERVAL_S = 300.0
#: The registered degradation class a retrieval-phase timeout-configuration alert is written under.
TIMEOUT_CONFIG_CLASS = "llm.timeout_config"

_OBSERVE_LOCK = threading.Lock()
#: PROCESS-WIDE live books, one per effective book parameter set (a driver builds many clients; the rate is the
#: engine's, not the client's). Keyed by the frozen DeadlineParams the book runs (window / min_samples / q from
#: [llm.deadline], long_tokens from [llm.deadline_observe]); inside a book the key is the model alias.
_OBSERVE_BOOKS: dict[DeadlineParams, RateBook] = {}
_OBSERVE_ALERT_LOGGED: dict[tuple[str, str], float] = {}
#: r1 MAJOR-1: the gateway's per-alias /model/info (timeouts + routes), cached per gateway base URL for this many
#: seconds (a failed read is cached too, so an unreadable gateway is not re-read per attempt).
MODEL_INFO_TTL_S = 300.0
#: Bound on the one metadata read (no inference); the dispatcher's own gateway read uses the same 8 s.
MODEL_INFO_READ_S = 8.0
#: {gateway base: (read at monotonic, {alias: timeout_s}, {alias: "<served_name>@<api_base>"})}
_GATEWAY_INFO: dict[str, tuple[float, dict[str, float], dict[str, str]]] = {}


def reset_observe_rates() -> None:
    """Forget every live observe-mode book and alert-log stamp (tests; a fresh process starts empty)."""
    with _OBSERVE_LOCK:
        _OBSERVE_BOOKS.clear()
        _OBSERVE_ALERT_LOGGED.clear()
        _GATEWAY_INFO.clear()


def _observe_book_params(params: DeadlineParams, observe: ObserveDeadlineParams) -> DeadlineParams:
    return replace(params, long_tokens=observe.long_tokens)


def observe_rate(
    model: str,
    params: DeadlineParams,
    observe: ObserveDeadlineParams,
    live_route: str | None = None,
) -> tuple[dict | None, str | None]:
    """``(rate, seed_ignored)`` for an observe-mode attempt on ``model``: the live book (full_load /
    last_full_load), else the measured seed (``source = "seed"``), else None (no rate known).

    r1 MINOR-4: a seed recorded with a ``seed_route`` is used only while the gateway's live route for the alias
    equals it; otherwise it is IGNORED (``seed_ignored`` = ``route_changed`` / ``route_unreadable``) and the
    caller stands on the fixed value and alerts."""
    bp = _observe_book_params(params, observe)
    with _OBSERVE_LOCK:
        book = _OBSERVE_BOOKS.get(bp)
        live = book.quantile(model, time.monotonic()) if book is not None else None
    if live is not None and live.get("rate_tps") is not None:
        return live, None
    seed = observe.seed_rate(model)
    if seed is None:
        return None, None
    want = observe.seed_route(model)
    if want is not None and live_route != want:
        return None, "route_unreadable" if live_route is None else "route_changed"
    return {"rate_tps": seed, "n": None, "source": "seed", "age_s": None}, None


def observe_note(
    model: str,
    params: DeadlineParams,
    observe: ObserveDeadlineParams,
    *,
    completion_tokens: object,
    busy_s: float | None,
) -> bool:
    """Book one completed observe-mode call into the process-wide live book. Returns whether it became a sample
    (completion_tokens >= the observe long_tokens and a positive busy time). Never raises."""
    if (
        not isinstance(completion_tokens, int)
        or isinstance(completion_tokens, bool)
        or busy_s is None
        or busy_s <= 0
    ):
        return False
    bp = _observe_book_params(params, observe)
    with _OBSERVE_LOCK:
        book = _OBSERVE_BOOKS.setdefault(bp, RateBook(bp))
        return book.add(
            model,
            end=time.monotonic(),
            completion_tokens=completion_tokens,
            forward_s=busy_s,
            load_frac=OBSERVE_LOAD_FRAC,
        )


#: Defensive stop for the dispatched-429 wait loop (OI-102 incident fix). ``hold_s`` is the
#: real bound; this only guarantees termination if the dispatch ladder is ever configured to
#: all-zero delays, where wall-clock accounting alone could never reach ``hold_s``.
_MAX_429_WAITS = 1000

logger = logging.getLogger(__name__)

#: Bilingual known-answer sentinel appended to head+tail of every STANDING-CANARY and re-pin
#: request (OI-116), and of every multi-item production text request ONLY while the
#: ``[embeddings].integrity_sentinels`` lever is on (R-122-38 dropped it from production text
#: requests; see :func:`embed_text_sentinels`). RU/EN mixed on purpose — it exercises both
#: tokenizer paths on a bilingual corpus. Changing this string invalidates every pinned
#: reference file.
EMBED_SENTINEL = (
    "km-embed-canary-v1: the quick brown fox jumps over the lazy dog; "
    "Проверка целостности вектора; 0123456789"
)

#: 30 fixed filler texts for the standing canary (`km embed-probe`) — bilingual, varied
#: length, so a bad response has realistic slots to corrupt (OI-116). Pinned: changing them
#: changes the canary payload but NOT the sentinel reference (that pins EMBED_SENTINEL only).
DEFAULT_PROBE_FILLER = [
    f"km-embed canary filler {i}: "
    + ("контроль целостности эмбеддингов" if i % 2 else "embedding integrity control line")
    + f" #{i:02d}"
    for i in range(30)
]

#: Directory of pinned per-alias sentinel reference vectors (embed_sentinel_<model>.json).
_SENTINEL_REFERENCE_DIR = REPO_ROOT / "src" / "km" / "common" / "data"

#: Per-process cache of loaded reference vectors (model -> vector | None).
_SENTINEL_REF_CACHE: dict[str, list[float] | None] = {}

#: Request-body keys a caller's ``extra_body`` may never rewrite on the /embeddings and
#: /rerank routes (the OI-68 rule ``_chat`` enforces by merge ordering): routing + payload.
_EMBED_RESERVED_BODY_KEYS = frozenset({"model", "input", "dimensions"})
_RERANK_RESERVED_BODY_KEYS = frozenset({"model", "query", "documents"})


def _sentinel_reference_path(model: str) -> Path:
    """Path of the pinned sentinel reference file for `model` (read at call time so
    tests can repoint _SENTINEL_REFERENCE_DIR)."""
    return _SENTINEL_REFERENCE_DIR / f"embed_sentinel_{model}.json"


#: Images per multi-image visual embed request (plan EMBEDCAP ROW 2 branch M): the visual serve's
#: owner-stated ``--max-num-seqs`` (R-122-23), one request in flight (R-122-24). A named constant,
#: independent of ``[extraction].embed_batch`` and of the text sentinels (visual carries none).
VISUAL_EMBED_GROUP = 8

#: Sentinel copies per wrapped request (head + tail, OI-116). The canary and the re-pin always
#: pass this explicitly; production text requests carry it only with the lever on.
EMBED_SENTINELS_PER_REQUEST = 2


def embed_text_sentinels(config: Config) -> int:
    """Sentinel copies a PRODUCTION multi-item text embed request carries: 2 or 0.

    Owner ruling R-122-38 (plan EMBEDCAP ROW 1 part B) dropped the OI-116 head/tail sentinels
    from production text requests; ``[embeddings].integrity_sentinels`` (km.toml-only, NOT
    admin-editable) re-enables them. 2 only when ``integrity_check`` AND
    ``integrity_sentinels`` are both true, else 0. The lever is a STRICT bool, type-checked
    whenever the key is present (``bool("false")`` is True, so a string must refuse, not
    silently re-enable). An ABSENT key means true — the pre-R-122-38 wrap — so the drop is an
    explicit km.toml declaration and every Config built without the key keeps today's shape.
    ``integrity_check`` keeps its own loose read and its meaning: the per-request C1 + C3 +
    count checks and the kill switch for all of them. The canary and the re-pin NEVER read
    this: they pass :data:`EMBED_SENTINELS_PER_REQUEST` explicitly.
    """
    emb = config.toml.get("embeddings") or {}
    lever = emb.get("integrity_sentinels", True)
    if not isinstance(lever, bool):
        raise ConfigError(
            "[embeddings].integrity_sentinels must be a bool (true/false), got "
            f"{type(lever).__name__} {lever!r}"
        )
    return EMBED_SENTINELS_PER_REQUEST if (bool(emb.get("integrity_check", False)) and lever) else 0


def embed_request_payload(embed_batch: int, n_sentinels: int) -> int:
    """Real inputs per embed request: ``embed_batch`` minus the sentinel copies, floor 1.

    ``[extraction].embed_batch`` is the REQUEST size in sequences, sentinels INCLUDED
    (R-122-24: one request = the serve's owner-stated ``--max-num-seqs``, R-122-23). ONE place
    computes the payload for the client slice, the embed stage's outer batch and the canary's
    split, so a change in the sentinel count moves the payload, never the request size.
    """
    return max(1, int(embed_batch) - int(n_sentinels))


def configured_embed_batch(config: Config) -> int:
    """``[extraction].embed_batch`` — the embed REQUEST size in sequences (code fallback 64)."""
    return int(config.toml.get("extraction", {}).get("embed_batch", 64))


def canary_request_count(config: Config, n_fillers: int | None = None) -> int:
    """Requests one standing-canary trial sends: the fillers split into serial requests of
    sentinel + ``embed_request_payload(embed_batch, 2)`` fillers + sentinel (plan EMBEDCAP ROW 1
    part A). Independent of the production sentinel lever — the canary always keeps its pair."""
    n = len(DEFAULT_PROBE_FILLER) if n_fillers is None else int(n_fillers)
    per = embed_request_payload(configured_embed_batch(config), EMBED_SENTINELS_PER_REQUEST)
    return max(1, -(-n // per))


#: Fixed instruction sent alongside the image on the vLLM passthrough (D-IMPL-12).
VISUAL_IMAGE_INSTRUCTION = "Represent the image."

#: connect / read / write / pool. Read must cover a full OCR page (20–52 s observed).
#:
#: R-136-32 (session 136): GENERATING routes no longer read this value — see
#: GENERATING_DEFAULT_MARGIN_S below. It stays the default of NON-generating calls only (embeddings
#: without a configured value). The paragraph below is the history of the 300 s value.
#:
#: 300 s (retune 2026-07-26, was 120): this is the SILENT default for every call site that
#: passes no ``read_timeout_s`` — the whole claim plane (resolve / contradict / entity_page
#: / topic_page) and the whole retrieval plane (router, composer, both rerank sites, every
#: ``embed_texts`` outside embed.py), all of which run against km-extract-1 during
#: ingestion. 120 s was breached under two-Spark contention (walk incident 2026-07-22) and
#: is a 15x mismatch against an 1800 s gateway; a client-side ReadTimeout is an
#: ``httpx.TransportError``, so ``_post`` retries it x3 and the wasted prefill is paid
#: three times. Worst case here is 3 x 300 + 3 s backoff = 903 s — far under the 7200 s
#: ``[orchestrator].stale_running_timeout_s``, so the reaper still cannot see a live job as
#: stale. Cost: a wedged retrieval call blocks /ask for 300 s instead of 120 s (accepted —
#: km-api is disabled today; revisit with data when the retrieval stack returns).
DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=30.0, pool=10.0)

#: R-136-32 (OI-750 close): the DEFAULT read timeout of a GENERATING call (``/chat/completions`` —
#: ``generate`` / ``generate_verbose`` / ``generate_stream`` / ``ocr_page``) that passes no
#: ``read_timeout_s`` is NOT :data:`DEFAULT_TIMEOUT`'s 300 s any more. A client read timeout exists only
#: to catch a hung request / lost connection; the gateway already cuts every alias at its OWN timeout
#: and answers 408 (and cancels upstream). So the default is that alias's gateway timeout (read from the
#: gateway's ``/model/info`` through the cached :meth:`LLMClient._gateway_info`) + this margin: the
#: gateway answers first, and its 408 is a whole response ``_post`` never re-sends (the extract
#: pattern, "client read above gateway so a 408 beats a x3-retried ReadTimeout"). 300 s was harmful: a
#: slow HEALTHY answer timed out and was re-sent up to 3 times (owner, R-136-32: "300s is almost
#: certainly NOT the right default value"). Non-generating calls (embeddings, rerank scoring) keep
#: DEFAULT_TIMEOUT / their own configured values; an explicit caller value always wins.
GENERATING_DEFAULT_MARGIN_S = 100.0
#: The default when the alias's gateway timeout cannot be read (gateway down, alias absent or listed with
#: conflicting rows): km-generate's served 1800 s + the margin — the documented extract-pattern 1900.
#: Deliberately NOT ``[extraction].gateway_timeout_s`` (3700) + 100: that mirror is the INGESTION aliases'
#: value (R-124-3), and an unreadable km-generate would then wait 3800 s on a hung request its own gateway
#: had cut at 1800 s. For an ingestion alias the fallback is client-first (1900 < 3700), which is still
#: 6x the old 300 s; the readable path gives such an alias its own 3800. A fallback value is NOT
#: gateway-anchored, so a ReadTimeout on it keeps the x3 ladder (r1 MINOR-1). The 1800 mirrors an
#: OWNER-SET value in the external LiteLLM project (km-generate's per-alias timeout); since a failed
#: refresh keeps the last good reading, this literal is reached only by a process that has never read
#: the gateway (r1 NIT-2).
GENERATING_DEFAULT_FALLBACK_S = 1800.0 + GENERATING_DEFAULT_MARGIN_S


def _is_generating_route(route: str) -> bool:
    """A route that DECODES output tokens (the ones a ``max_tokens`` budget applies to)."""
    return route.endswith("/chat/completions") or route.endswith("/completions")


#: Explicit so the fan-out token budget is pinnable. httpx's implicit default is the same
#: 100/20, but an IMPLICIT default cannot be asserted on — and silently serialising 12
#: concurrent extract batches on a lowered client limit would look exactly like
#: "cross-endpoint didn't help" (design §5.4). Pinned by
#: tests/unit/common/test_slot_fanout.py::test_t11_httpx_client_pool_admits_the_full_token_budget.
CLIENT_LIMITS = httpx.Limits(max_connections=100, max_keepalive_connections=20)

#: km-rerank is bge-reranker-v2-m3 — XLM-R with ``max_position_embeddings=8194``. vLLM
#: refuses a larger ``--max-model-len`` and the documented override causes CUDA
#: out-of-bounds, so 8192 is ARCHITECTURAL, not a tunable: deliberately NOT a km.toml key.
RERANK_CONTEXT_WINDOW_TOKENS = 8192

#: A cross-encoder scores query+document as ONE sequence: ``<s> q </s></s> d </s>``.
RERANK_PAIR_SPECIAL_TOKENS = 4

#: Resolved tokenizer for the rerank input bound, keyed by configured path for the BGE-M3
#: (bge profile) tokenizer and by ``"qwen3-reranker:" + path`` for the Qwen3 one (None = the
#: artifact is unavailable — see ``LLMClient._rerank_tokenizer``).
_RERANK_TOKENIZER_CACHE: dict[str, Tokenizer | None] = {}
#: OI-495: load-and-set of ``_RERANK_TOKENIZER_CACHE`` runs under this lock. The bare
#: check-then-set let every concurrent first rerank load the ~17 MB tokenizer itself (4-5 s
#: under 8-way contention in a bake-off, ~0.45 s cold single-threaded — RR P6/P9).
_RERANK_TOKENIZER_LOCK = threading.Lock()
#: Key prefix of the Qwen3-Reranker tokenizer in ``_RERANK_TOKENIZER_CACHE``.
_QWEN3_TOKENIZER_KEY = "qwen3-reranker:"


# ------------------------------------------------------------------ rerank identity (lane rr)

#: A POSITIVE identity read is trusted this long (per alias + gateway). NOT process-lifetime like
#: the prompt registry's cache: a stale reranker identity after a re-serve without a restart is
#: silent AND severe (Qwen3 fed raw, or bge fed the Qwen3 template); the swap runline restarts
#: km-api anyway — the TTL only bounds the no-restart case.
RERANK_IDENTITY_TTL_S = 60.0
#: An EMPTY (unread) read is cached this long, so a dead engine refuses fast once per window
#: instead of holding an /ask slot for a full read per question.
RERANK_IDENTITY_NEGATIVE_TTL_S = 10.0
#: Per-hop timeout of the identity read (serving.py's default is 8 s per hop).
RERANK_IDENTITY_TIMEOUT_S = 2.0


@dataclass(frozen=True)
class RerankIdentity:
    """The served reranker behind one alias, matched to its registered profile."""

    alias: str
    root: str
    profile: RerankProfile
    #: The engine-reported ``max_model_len`` (``None`` when the engine reports none).
    max_model_len: int | None

    @property
    def template(self) -> RerankTemplate | None:
        return template_for(self.profile)

    def stamp(self) -> dict[str, Any]:
        """The trace carrier ``stages.rerank_model`` (coordinates only, no template text)."""
        tpl = self.template
        return {
            "model_root": self.root,
            "profile": self.profile.profile_id,
            "template_id": self.profile.template_id,
            "template_sha256": tpl.sha256 if tpl is not None else None,
            "max_model_len": self.max_model_len,
        }


def _default_rerank_identity_reader(alias: str, base_url: str, api_key: str) -> list[dict]:
    """The reranker behind ``alias`` as the OWNER STATES it (OI-1320; R-147-263 / R-147-264): the endpoint -> model
    record's entry (``km.common.modelmap.stated``) as one ``{"root", "max_model_len"}`` row, ``[]`` when nothing is
    stated (:func:`resolve_rerank_identity` then refuses, as for an unread engine). No engine host and no gateway is
    read; ``base_url`` / ``api_key`` are unused (kept: the seam's shape)."""
    from km.common import modelmap

    b = modelmap.stated(alias)
    return [{"root": b.model, "max_model_len": b.max_model_len}] if b.model else []


#: The module-level identity reader: ``(alias, base_url, api_key) -> [{"root", "max_model_len"}]``.
#: A SEAM — tests/conftest.py pins it (autouse) so no unit/integration test reads the live plane;
#: an ``LLMClient(rerank_identity_reader=...)`` overrides it per client.
rerank_identity_reader: Callable[[str, str, str], list[dict]] = _default_rerank_identity_reader
#: Clock seam for the TTL tests.
_rerank_identity_clock: Callable[[], float] = time.monotonic
_RERANK_IDENTITY_CACHE: dict[tuple[str, str, str], tuple[float, tuple[dict, ...]]] = {}
_RERANK_IDENTITY_LOCK = threading.Lock()


def rerank_identity_cache_clear() -> None:
    """Drop every cached rerank identity read (tests; an operator restart does it too)."""
    with _RERANK_IDENTITY_LOCK:
        _RERANK_IDENTITY_CACHE.clear()


def _read_rerank_rows(
    alias: str, base_url: str, api_key: str, reader: Callable[[str, str, str], list[dict]]
) -> tuple[dict, ...]:
    key = (alias, base_url, api_key)
    now = _rerank_identity_clock()
    with _RERANK_IDENTITY_LOCK:
        hit = _RERANK_IDENTITY_CACHE.get(key)
        if hit is not None and hit[0] > now:
            return hit[1]
    # The read runs OUTSIDE the lock (it is network I/O); two racing misses both read, the
    # later write wins — harmless, both are fresh.
    rows = tuple(dict(r) for r in (reader(alias, base_url, api_key) if base_url else []) or [])
    ttl = RERANK_IDENTITY_TTL_S if rows else RERANK_IDENTITY_NEGATIVE_TTL_S
    with _RERANK_IDENTITY_LOCK:
        _RERANK_IDENTITY_CACHE[key] = (now + ttl, rows)
    return rows


def resolve_rerank_identity(alias: str, rows: tuple[dict, ...] | list[dict]) -> RerankIdentity:
    """Match an identity read to ONE registered profile, or raise ``RerankIdentityError``."""
    roots = sorted({str(r.get("root") or "") for r in rows if r.get("root")})
    registry = sorted(RERANK_REGISTRY)
    if len(rows) != 1 or len(roots) != 1:
        reason = "unread" if not rows else "ambiguous"
        raise RerankIdentityError(
            f"rerank identity refused: {reason} identity for alias {alias!r} (roots read "
            f"{roots}; registry {registry}). A reranker is never run on a guessed profile — "
            "check the model stated for the alias (`km models show`; state it with `km models state`)."
        )
    root = roots[0]
    profile = RERANK_REGISTRY.get(root)
    if profile is None:
        raise RerankIdentityError(
            f"rerank identity refused: alias {alias!r} serves the UNREGISTERED root {root!r} "
            f"(registry {registry}). Add a profile to km.common.rerank_profiles.REGISTRY only "
            "with a demonstrated effect (D-IMPL-191)."
        )
    mml = rows[0].get("max_model_len")
    return RerankIdentity(
        alias=alias,
        root=root,
        profile=profile,
        max_model_len=mml if isinstance(mml, int) and not isinstance(mml, bool) else None,
    )


# ------------------------------------------------------------------ embed serve identity (OI-519)

#: A POSITIVE embed serve-identity read is trusted this long per (alias, gateway) — the rerank
#: identity reader's pattern (RERANK_IDENTITY_TTL_S). A canary process running 25 trials reads
#: it at most once per window; a worker never reads it (the canary CLI is the only caller).
SERVE_IDENTITY_TTL_S = 60.0
#: An UNREAD result is cached this long, so a dead engine costs one bounded read per window.
SERVE_IDENTITY_NEGATIVE_TTL_S = 10.0
#: Per-hop timeout of the identity read (gateway /model/info, engine /v1/models, /version,
#: /metrics) — bounded, never serving.py's 8 s default.
SERVE_IDENTITY_TIMEOUT_S = 2.0


#: OI-1320: the ``read_source`` of a serve identity taken from the owner's statement, not read off an engine.
STATED_SERVE_IDENTITY_SOURCE = (
    "stated: the endpoint -> model record (km.common.modelmap.stated; R-147-264)"
)


def stated_serve_identity(alias: str, *, config: Any = None) -> dict | None:
    """The embed serve identity as the OWNER STATES it (OI-1320; R-147-263 / R-147-264), in the shape of
    ``km.common.serving.engine_serve_identity``'s record: ``served_id`` / ``root`` / ``max_model_len`` from the
    endpoint -> model record (``km.common.modelmap.stated``); the engine-only fields (``vllm_version`` and the three
    cache labels) cannot be stated there and are UNREAD (never evidence of change, ``embed_pin``). None when nothing is
    stated. No engine host and no gateway is read. Never raises."""
    from datetime import UTC, datetime

    from km.common import modelmap, serving

    try:
        b = modelmap.stated(alias, config=config)
    except Exception:  # noqa: BLE001 — stated() never raises; belt and braces
        return None
    if not b.model:
        return None
    record: dict[str, Any] = {
        "schema": serving.SERVE_IDENTITY_SCHEMA,
        "alias": alias,
        "served_id": b.served_name,
        "root": b.model,
        "max_model_len": b.max_model_len,
        "vllm_version": None,
        "cache_dtype": None,
        "block_size": None,
        "enable_prefix_caching": None,
        "serve_extra": {},
        "engine": None,
        "read_source": STATED_SERVE_IDENTITY_SOURCE,
        "read_at": datetime.now(UTC).isoformat(),
        "stated_at": b.at,
        "unreadable_residual": list(serving.SERVE_IDENTITY_UNREADABLE_RESIDUAL),
    }
    record["unread_fields"] = [
        f for f in serving.SERVE_IDENTITY_COMPARED_FIELDS if record.get(f) is None
    ]
    return record


def _default_serve_identity_reader(alias: str, base_url: str, api_key: str) -> dict | None:
    """OI-1320: the STATED serve identity (:func:`stated_serve_identity`), never an engine-host read."""
    return stated_serve_identity(alias)


#: The module-level embed serve-identity reader ``(alias, base_url, api_key) -> dict | None``.
#: A SEAM — tests/conftest.py pins it (autouse) to "unread" so no unit/integration test reads
#: the live plane.
serve_identity_reader: Callable[[str, str, str], dict | None] = _default_serve_identity_reader
#: Clock seam for the TTL tests.
_serve_identity_clock: Callable[[], float] = time.monotonic
_SERVE_IDENTITY_CACHE: dict[tuple[str, str, str], tuple[float, dict | None]] = {}
_SERVE_IDENTITY_LOCK = threading.Lock()


def serve_identity_cache_clear() -> None:
    """Drop every cached embed serve-identity read (tests; a process restart does it too)."""
    with _SERVE_IDENTITY_LOCK:
        _SERVE_IDENTITY_CACHE.clear()


def read_serve_identity(
    alias: str, base_url: str | None, api_key: str | None, *, fresh: bool = False
) -> dict | None:
    """The embed serve identity behind ``alias`` — the OWNER'S STATEMENT (:func:`stated_serve_identity`, OI-1320).

    Cached per (alias, gateway) for ``SERVE_IDENTITY_TTL_S`` on a read and
    ``SERVE_IDENTITY_NEGATIVE_TTL_S`` on an unread. ``fresh=True`` bypasses the cache (the
    re-pin and stamp paths — an operator act reads the serve it is about to bake in). Never
    raises; None = unread.
    """
    key = (alias, str(base_url or ""), str(api_key or ""))
    now = _serve_identity_clock()
    if not fresh:
        with _SERVE_IDENTITY_LOCK:
            hit = _SERVE_IDENTITY_CACHE.get(key)
            if hit is not None and hit[0] > now:
                return hit[1]
    try:
        rec = serve_identity_reader(alias, key[1], key[2]) if key[1] else None
    except Exception as exc:  # noqa: BLE001 — an identity read never breaks the canary
        logger.warning("serve identity read for %s failed (unread): %s", alias, exc)
        rec = None
    ttl = SERVE_IDENTITY_TTL_S if rec else SERVE_IDENTITY_NEGATIVE_TTL_S
    with _SERVE_IDENTITY_LOCK:
        _SERVE_IDENTITY_CACHE[key] = (now + ttl, rec)
    return rec


def _load_tokenizer_file(path: Path) -> Tokenizer:
    """Load one tokenizers-JSON file (a seam for the OI-495 once-per-process test)."""
    from tokenizers import Tokenizer  # lazy: keep llm importable without the wheel

    return Tokenizer.from_file(str(path))


def rerank_pair_tokens(profile: RerankProfile, tokenizer: Any, query: str, document: str) -> int:
    """The token count the rerank bound uses for ONE (query, document) pair under ``profile``.

    bge: each side counted alone with its 2 specials removed, + the profile's 4 pair specials
    (``count_tokens`` includes a sequence's 2 specials). Qwen3: the concatenated pair counted
    with no added specials + the profile's 0 (RR P4: equal to the engine's
    ``meta.tokens.input_tokens`` on 56/56). Pure — the offline row-3 criterion calls it.
    """
    if profile.tokenizer == TOKENIZER_BGE_M3:
        q = max(0, count_tokens(query, tokenizer) - 2)
        d = max(0, count_tokens(document, tokenizer) - 2)
        return q + d + profile.pair_special_tokens
    return (
        len(tokenizer.encode(query + document, add_special_tokens=False).ids)
        + profile.pair_special_tokens
    )


@dataclass(frozen=True)
class RerankCut:
    """One over-window document a rerank call scored on the part that FITS (R-110-11 B).

    Session 111 lane rrt. ``index`` is the document's position in the CALLER's list (the point
    path maps it to a chunk id); the token counts are the DOCUMENT side by the active profile's
    own tokenizer (no specials, no template), ``pair_tokens`` is the pair as SENT after the cut
    (<= ``window``). Coordinates only — never text (the record reaches the trace and the SSE
    ``final`` frame, T10-DA-1).
    """

    index: int
    original_tokens: int
    kept_tokens: int
    pair_tokens: int
    window: int
    tokenizer: str

    def as_record(self) -> dict[str, Any]:
        """The trace/ledger shape (the caller adds the chunk id it maps ``index`` to)."""
        return {
            "original_tokens": self.original_tokens,
            "kept_tokens": self.kept_tokens,
            "pair_tokens": self.pair_tokens,
            "window": self.window,
            "tokenizer": self.tokenizer,
        }


def _document_tokens(profile: RerankProfile, tokenizer: Any, document: str) -> int:
    """The DOCUMENT side's token count under ``profile`` (no specials)."""
    if profile.tokenizer == TOKENIZER_BGE_M3:
        return max(0, count_tokens(document, tokenizer) - 2)
    return len(tokenizer.encode(document, add_special_tokens=False).ids)


def truncate_rerank_document(
    profile: RerankProfile,
    tokenizer: Any,
    wire_query: str,
    document: str,
    template: RerankTemplate | None,
    window: int,
) -> tuple[str, int, int, int]:
    """Cut the RAW ``document`` so its pair with ``wire_query`` fits ``window`` (R-110-11 B).

    Session 111 lane rrt. The cut is by the PROFILE's own tokenizer: the raw document is encoded
    (no specials), sliced at the end character offset of the last kept token, re-wrapped by the
    profile's template (Qwen3; bge sends it raw) and the WHOLE pair is re-counted with
    :func:`rerank_pair_tokens` — the count the bound itself uses — shrinking until it fits (a
    boundary can merge differently, and several byte-level tokens can share one character's
    offsets). The query and the template are never cut. Pure (the offline criterion calls it).

    Returns ``(cut_document, original_tokens, kept_tokens, pair_tokens)`` — document-side counts,
    and the pair as it will be sent; the cut is never empty. Raises ``RerankInputTooLong`` when
    the query + template + pair specials leave no room for any NON-EMPTY prefix of the document.
    """

    def wrap(d: str) -> str:
        return template.document(d) if template is not None else d

    original = _document_tokens(profile, tokenizer, document)
    overhead = rerank_pair_tokens(profile, tokenizer, wire_query, wrap(""))
    room = window - overhead
    if room <= 0:
        raise RerankInputTooLong(
            f"rerank query + template + pair specials = {overhead} tokens leave no room for a "
            f"document in the {window}-token window; the query is never cut."
        )
    ends = [end for _start, end in tokenizer.encode(document, add_special_tokens=False).offsets]
    keep = min(room, len(ends))
    while keep > 0:
        cut = document[: ends[keep - 1]]
        pair = rerank_pair_tokens(profile, tokenizer, wire_query, wrap(cut))
        if pair <= window:
            return cut, original, _document_tokens(profile, tokenizer, cut), pair
        keep = max(0, keep - max(1, pair - window))
    # Fable r1 finding 1: no non-empty prefix of the passage fits (the room is spent by the
    # query + template, or a boundary merge adds tokens back) — an EMPTY passage is never sent
    # as a "scored" cut; this is the no-room case.
    raise RerankInputTooLong(
        f"rerank query + template + pair specials = {overhead} tokens leave room for no "
        f"non-empty prefix of the document in the {window}-token window; the query is never cut."
    )


def warm_rerank_tokenizers(config: Config) -> dict[str, str]:
    """km-api boot (session 111 lane rr, RR PLAN row 3): EVERY registry profile's tokenizer
    FILE must exist, and each is loaded once into the process cache (OI-495 warm-up).

    NETWORK-FREE (no identity read — the plane may be down at boot). Raises ``ConfigError`` on
    a missing file so km-api stops at start-up; returns ``{kind: path}`` for the log.
    """
    client = LLMClient.__new__(LLMClient)  # a bare holder: only .config is read below
    client.config = config
    out: dict[str, str] = {}
    for kind in sorted({p.tokenizer for p in RERANK_REGISTRY.values()}):
        path = tokenizer_path(config, kind)
        if path is None or not path.is_file():
            raise ConfigError(
                f"rerank tokenizer {kind!r} not found at {path} — every registered reranker "
                "profile needs its tokenizer file at km-api start-up. Run "
                "deploy/fetch-models.sh (models/ is gitignored)."
            )
        tok = (
            client._rerank_tokenizer()
            if kind == TOKENIZER_BGE_M3
            else client._qwen3_rerank_tokenizer()
        )
        if tok is None:
            raise ConfigError(f"rerank tokenizer {kind!r} at {path} failed to load")
        out[kind] = str(path)
    return out


def _is_context_overflow_body(body: str) -> bool:
    """True when a 400 body says ``prompt (+ max_tokens)`` exceeded the model window.

    Deliberately broader than the literal ``"ContextWindowExceeded"`` LiteLLM wraps vLLM's
    overflow in: a raw vLLM/OpenAI 400 is phrased only "This model's maximum context length
    is N tokens", which escaped the old matcher and surfaced as a raw ``HTTPStatusError``,
    defeating synth's shrink-retry (a silent break of a degrade path).

    There is exactly ONE phrase list, here (OI-93 dedupe); ``is_context_overflow_400``
    below is the exception-shaped 400-status wrapper every caller goes through.
    A generic bad request still returns False and still raises.
    """
    body = body.lower()
    return (
        "contextwindowexceeded" in body
        or "maximum context length" in body
        or ("max_tokens" in body and ("max_model_len" in body or "context" in body))
    )


def is_context_overflow_400(exc: BaseException) -> bool:
    """A 400 whose body says ``prompt + max_tokens`` exceeded the model window.

    The exception-shaped wrapper around :func:`_is_context_overflow_body`: the 400-status
    gate plus a defensive body read. Callers treat a True like a truncation and BISECT
    (a smaller sub-batch has a smaller prompt and more output room) rather than failing
    the stage; a generic bad request returns False and still raises.

    Hoisted here from ``km.claims.extract`` (OI-93/OI-92): ``km.synth.entity_page`` and
    ``km.synth.topic_page`` were importing a private name out of the claims plane to get
    it. Fail-CLOSED on an unreadable body — bisecting on a guess loops.
    """
    resp = getattr(exc, "response", None)
    if resp is None or getattr(resp, "status_code", None) != 400:
        return False
    try:
        body = resp.text or ""
    except Exception:  # noqa: BLE001
        return False
    return _is_context_overflow_body(body)


#: The prompt-token count a context-overflow 400 reports, in the phrasings seen on this stack: LiteLLM's
#: ``ContextWindowExceededError: 41000 input tokens + ...``, vLLM's ``your request has 41000 input tokens``, and the
#: OpenAI-shaped ``(41000 in the messages, ...)``.
_OVERFLOW_PROMPT_RES = (
    re.compile(r"(\d+)\s+input tokens", re.IGNORECASE),
    re.compile(r"\((\d+)\s+in the messages", re.IGNORECASE),
)


def context_overflow_prompt_tokens(exc: BaseException) -> int | None:
    """The prompt length (tokens, as the ENGINE counted them) a context-overflow 400 reports, or None when the body
    names none or cannot be read. Only meaningful when :func:`is_context_overflow_400` is True; never raises.

    s144-outbudget review m1/m2: since R-144-15 the extract budget is window - margin - an ESTIMATED prompt; an
    estimate that missed by more than the margin is self-healed once with the engine's own count."""
    resp = getattr(exc, "response", None)
    try:
        body = (getattr(resp, "text", "") or "") if resp is not None else str(exc)
    except Exception:  # noqa: BLE001
        return None
    for rx in _OVERFLOW_PROMPT_RES:
        m = rx.search(body)
        if m:
            n = int(m.group(1))
            return n if n > 0 else None
    return None


def km_generate_thinking_budget(toml: dict | None) -> int | None:
    """``[llm.km_generate].thinking_token_budget`` (km.toml-only; CODE DEFAULT absent = no field).

    R-137-3 (owner, session 137): every km-generate request carries vLLM's ``thinking_token_budget``
    so the Qwen3.8 reasoning trace cannot consume the whole ``max_tokens`` and return an EMPTY answer
    (OI-752: finish_reason 'length', content empty). Measured before the ruling on the production ask
    path: empty answers 5/10 unbudgeted vs 0/20 budgeted (eval/reports/session-137/c3/C3-RESULT.txt).
    A non-positive or non-int value raises here, at client build, loudly.
    """
    section = ((toml or {}).get("llm") or {}).get("km_generate") or {}
    if "thinking_token_budget" not in section:
        return None
    value = section["thinking_token_budget"]
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(
            f"[llm.km_generate].thinking_token_budget must be a positive integer, got {value!r}"
        )
    return value


def _render_reasoning(body: dict, model: str, budget: int | None, table: ReasoningTable) -> None:
    """OI-799: the ONE place a chat body's reasoning fields are decided — ``km.common.reasoning.render`` turns the
    stated intent into ``model``'s profile fields and fills the profile's budget field (R-137-3: km-generate's
    ``thinking_token_budget``, unless the caller set it). Under the code-default table this is the pre-OI-799 body,
    byte for byte."""
    render_reasoning(body, model, budget=budget, table=table)


def thinking_kwargs(enabled: bool) -> dict:
    """The chat-template switch that decides whether the serve emits a reasoning trace.

    Owner ruling 2026-09-14: **every** call site that can reach ``km-generate`` states this
    explicitly. The served engines think BY DEFAULT — an ABSENT ``chat_template_kwargs`` renders
    the Qwen3 chat template with ``enable_thinking=true`` (probe
    ``eval/reports/session-86/e6-w2/default-thinking-probe.json``, ``vllm-0.29.0-tp2``), so the
    model spends its output budget on ``reasoning_content`` and returns EMPTY ``content``. At a
    small budget that is `finish_reason='length'` with nothing in it: the D-IMPL-13 retry doubles
    once and raises ``LLMEmptyAnswer``. Measured consequences in surge run 3 (992 items): 74
    router degrades and 147/147 RU rerank-translation failures, both zero in run 2 on the
    pre-parser serve.

    It is a RENDER switch, not a model behaviour — which is why it satisfies D-IMPL-191's
    "name a NON-MODEL mechanism" clause where a prompt instruction would not.

    ⚠ Two serves, one flag: ``generate_model()`` resolves to ``km-generate`` in the retrieval
    phase and to ``km-extract-1`` in the ingestion phase. The extract serve's reasoning PARSER is
    unmeasured, so on it an unstripped trace would land INSIDE ``content`` rather than being
    split out — a claim-plane site that sends ``false`` is protected on both.

    Returns the ``extra_body`` fragment; merge it beside the OI-57 cache buster, e.g.
    ``extra_body={"cache": {"no-cache": True}, **thinking_kwargs(False)}``. The OI-68 merge order
    in :meth:`LLMClient._chat` means an ``extra_body`` key can only ADD to the request body.

    OI-799 (owner R-142-144): the fragment is the call site's INTENT. The wire fields are decided per MODEL in ONE
    place, ``km.common.reasoning`` (its profile table, overridable by km.toml ``[llm.reasoning]``), when the client's
    chat transports render the body (:func:`_render_reasoning`). For every serve today the intent IS the wire form.
    """
    return intent_fragment(enabled)


class LLMConfigError(RuntimeError):
    pass


class LLMError(RuntimeError):
    """Base class for LLM response-contract violations."""


class EmbedInputTooLong(LLMError):
    """The gateway rejected an embedding input as over the model's context window.

    REACHABLE, and deliberately so (OI-93). The chunker's hard cap (OI-9) covers the
    CHUNK route only — it says nothing about the other two producers, both of which
    embed inputs no chunker ever sized:

    * ``km.synth.revision._embed_page_markdown`` embeds a whole entity/topic page and
      CATCHES this exception as its shrink-retry signal (halve the snippet, retry) —
      i.e. a live degrade path depends on it being raised;
    * ``embed_visual`` forwards uncapped page renders and figure crops.

    Anyone triaging an overflow incident from this class should therefore look at the
    INPUT's producer, not for a broken chunker cap. The dedicated type also lets the
    integration tests assert the chunk-route guarantee end-to-end.

    OI-615 r1 MAJOR-1: ``km.ingest.embed`` marks a visual refusal of a crop that provably fits the
    window with ``config_fault`` / ``config_facts`` before re-raising it (a configuration fault of
    ours, never an image fault); every other raise leaves them None.
    """

    config_fault: str | None = None
    config_facts: dict | None = None
    #: OI-615 / D-300: set ONLY when the CLIENT refused the image before sending it (no request
    #: went out) — ``VISUAL_PRECHECK_ASPECT_RATIO`` for an aspect ratio over the engine's limit.
    #: ``km.ingest.embed`` skips such a crop at once: shrinking keeps the ratio, so no shrink is
    #: tried, and a client refusal is never a configuration fault of the serve. None otherwise.
    precheck_reason: str | None = None


class EmbedIntegrityError(LLMError):
    """A batched embedding response failed the per-request integrity check twice (OI-116).

    The observed serving fault is slot-level corruption that preserves norm, dimension,
    and index contiguity — a returned vector is the embedding of a DIFFERENT input. Every
    multi-item production text request is checked for unit norm (C1), distinct-input
    non-duplication (C3) and the vector count. The sentinel legs — two sentinel copies
    head+tail, their agreement (C2a) and the pinned reference (C2b) — run on production
    requests only while ``[embeddings].integrity_sentinels`` is on (dropped by owner ruling
    R-122-38), and ALWAYS in the standing canary and the re-pin. Fail-CLOSED: writing a
    known-bad vector is the silent degradation the project treats as always-a-bug
    (invariant 5); ``[embeddings] integrity_check = false`` is the kill switch.
    """


class RerankInputTooLong(LLMError):
    """A rerank query+document PAIR would exceed km-rerank's 8192-token window.

    Unlike the embedding case this is guaranteed by construction, not merely possible:
    the cross-encoder scores query+document in ONE sequence and the window EQUALS
    ``[chunk].hard_cap_tokens``, so at the chunker's guaranteed cap the pair overflows for
    any non-empty query (it is unreached live only because the largest chunk is 3,878
    tokens). km-rerank is DOWN, so whether vLLM 400s or SILENTLY TRUNCATES is
    unverifiable — and silent truncation would degrade ranking with zero signal. Bounding
    client-side makes both futures observable. NOTE the type does NOT yet buy a distinct
    wire ``error_class``: ``ask.py`` maps every ``LLMError`` subclass to
    ``model_unavailable`` (T10-DA-1's mapping is type-based and DELIBERATELY coarse), so
    today an over-window pair is indistinguishable on the wire from a dead endpoint. The
    typed exception merely ENABLES a distinct class if a retrieval-phase session adds a
    mapping arm — which requires consciously revisiting that deliberate coarseness.
    """


class RerankGuardUnavailable(LLMError):
    """A Qwen3-profile pair reaches the window by its BYTE bound and the Qwen3 tokenizer that
    would count it exactly is missing — the bound FAILS CLOSED (session 111 lane rr, RR row 3).

    Distinct from ``RerankInputTooLong`` (a COUNTED overflow): here nothing was counted. The bge
    profile keeps its fail-open-with-WARNING leg instead (today's behaviour)."""


class RerankIdentityError(LLMError):
    """The weights serving a rerank alias could not be matched to ONE registered profile.

    Session 111 lane rr (RR PLAN row 1, D-IMPL-318). Raised on an UNREAD identity (the gateway
    or the engine did not answer), an AMBIGUOUS one (two rows for one alias) and an UNREGISTERED
    root. Never a fallback: the reranker "fallback" would be scoring the raw pair, the
    known-worse arm for a templated model (raw recall@10 0.20-0.33 vs ~0.9 templated). The
    message starts ``rerank identity refused:`` so a log line cannot be read as a plane
    failure. On the wire it is ``model_unavailable`` like every ``LLMError``; km-api's /ask
    handler also writes the throttled ledger class ``retrieval.rerank_identity_refused``.
    """


class LLMEmptyAnswer(LLMError):
    """`generate` got empty content twice (D-IMPL-13 defensive contract).

    ``finish_reason`` / ``stop_reason`` are the re-send's :meth:`LLMClient._finish_signals`, set by
    ``generate_verbose`` (None where the raiser had none), so a caller can name why the reply was empty."""

    finish_reason: str | None = None
    stop_reason: str | None = None


# ---- WA-5 (OI-1173, owner R-147-9): the tail-loop measure ------------------------------------------------------------
# R-147-9 observes runaway generation across the small and the larger ingest: per call, the finish reason ('repetition' =
# the engine's guard stopped a loop; 'length' = the loop ran to max_tokens), and the repeated segment's period in
# characters and tokens with its repeat count, COUNTS ONLY on the ledger. The measure is the session-146 content look
# (D-1494: "one 178-character segment repeats ~1,281 times") made exact and deterministic: the SHORTEST period p whose
# p-periodic SUFFIX of the content is the longest. A runaway that ends a call (either finish) is by construction a
# loop at the END of the content; an interior loop the model left again is not a tail loop (the length-cut screen's
# `cut_screen` family and the local-only body copy still see it). Pure stdlib, no model call, no tokenizer.

#: a loop is reported only when its periodic tail holds at least this many FULL copies of the period ...
TAIL_LOOP_MIN_REPEATS = 3
#: ... and covers at least this many characters. Below the smallest loop an engine guard can stop: at the shipped
#: guards' min_count (km.toml [extraction] / [ocr] repetition_detection) a one-character token repeated min_count
#: times is >= 120 characters, so every engine-stopped loop passes this floor (a CONVENTION, not a measured floor).
TAIL_LOOP_MIN_CHARS = 64
#: the longest period searched, in characters (the recorded runaway's was 178; D-1494).
TAIL_LOOP_MAX_PERIOD_CHARS = 8192
#: characters compared before the full window test (a cheap reject; correctness never depends on it)
_TAIL_LOOP_PRECHECK = 32


@dataclass(frozen=True)
class TailLoop:
    """The loop at the end of one response (character counts only — never text).

    ``period_chars`` is the minimal period of the periodic tail; ``repeats`` its FULL copies (a partial last copy,
    cut by max_tokens or by the engine's stop, is in ``loop_chars`` but not counted); ``loop_chars`` the characters
    the periodic tail covers (it starts at ``content_chars - loop_chars``)."""

    period_chars: int
    repeats: int
    loop_chars: int
    content_chars: int

    def period_tokens(self, completion_tokens: object) -> int | None:
        """The period in MODEL tokens, ESTIMATED from the call's own chars-per-token ratio:
        ``round(period_chars * completion_tokens / content_chars)``, at least 1 (D-1524's "character estimate").

        No tokenizer is used: the served model is read from one mapping only (R-146-14) and the client holds no
        tokenizer for it. An upper bound a reader can recompute from the booked fields is
        ``period_chars * completion_tokens / loop_chars`` (every completion token assumed inside the loop). None
        when the completion count is unknown. A single-character run (a whitespace loop) has a character period of 1
        whatever its token, so its token period is not recoverable from the text: the estimate then reads 1."""
        if not isinstance(completion_tokens, int) or isinstance(completion_tokens, bool):
            return None
        if completion_tokens <= 0 or self.content_chars <= 0:
            return None
        return max(1, round(self.period_chars * completion_tokens / self.content_chars))


def _tail_periodic(text: str, n: int, p: int, length: int) -> bool:
    """True when the last ``length`` characters of ``text`` (n = len(text)) have period ``p``."""
    return text[n - length : n - p] == text[n - length + p : n]


def _tail_run_length(text: str, n: int, p: int, known: int) -> int:
    """The length of the longest ``p``-periodic suffix, given that the last ``known`` characters are p-periodic.

    Periodicity of a suffix is monotone in its length, so a doubling probe then a binary search finds the exact
    boundary with O(log n) slice comparisons (each a C-level compare)."""
    lo = known
    while lo < n:
        nxt = min(n, lo * 2)
        if not _tail_periodic(text, n, p, nxt):
            hi = nxt
            while hi - lo > 1:
                mid = (lo + hi) // 2
                if _tail_periodic(text, n, p, mid):
                    lo = mid
                else:
                    hi = mid
            return lo
        lo = nxt
    return n


def tail_loop(text: object) -> TailLoop | None:
    """WA-5 — the verbatim loop at the end of ``text``, or None. Deterministic; never raises; no model call.

    For every candidate period ``p`` (1 .. :data:`TAIL_LOOP_MAX_PERIOD_CHARS`, and at most a third of the text) the
    tail is tested for ``max(TAIL_LOOP_MIN_REPEATS * p, TAIL_LOOP_MIN_CHARS)`` characters of exact p-periodicity; a
    passing ``p`` gets its exact periodic-suffix length. The reported loop is the candidate covering the MOST
    characters, ties to the smaller period. Why max coverage, not the first period found: a short period can repeat
    briefly inside the true segment at the cut point (e.g. a run of spaces); by the Fine-Wilf theorem such a run is
    shorter than its period plus the true period, while the true loop covers at least TAIL_LOOP_MIN_REPEATS true
    periods — so the true loop always covers more. A multiple of an accepted period whose test window lies inside
    that period's run adds nothing and is skipped (this bounds the work on a long single-character run).

    A counter loop (``item 1, item 2, ...``) and a legitimate run of empty units (``"u201": {...}, "u202": ...``)
    are NOT exactly periodic (the digits move), so neither is reported: the length-cut screen's
    ``incrementing-drift`` member covers them.
    """
    try:
        if not isinstance(text, str):
            return None
        n = len(text)
        if n < TAIL_LOOP_MIN_CHARS:
            return None
        pmax = min(TAIL_LOOP_MAX_PERIOD_CHARS, n // TAIL_LOOP_MIN_REPEATS)
        last = text[n - 1]
        accepted: list[tuple[int, int]] = []
        for p in range(1, pmax + 1):
            if text[n - 1 - p] != last:
                continue
            span = max(TAIL_LOOP_MIN_REPEATS * p, TAIL_LOOP_MIN_CHARS)
            if span > n:
                break  # span only grows with p
            if any(p % q == 0 and span <= run for q, run in accepted):
                continue
            k = min(p, _TAIL_LOOP_PRECHECK)
            if text[n - k : n] != text[n - k - p : n - p]:
                continue
            if not _tail_periodic(text, n, p, span):
                continue
            accepted.append((p, _tail_run_length(text, n, p, span)))
        if not accepted:
            return None
        p, run = max(accepted, key=lambda t: (t[1], -t[0]))
        return TailLoop(period_chars=p, repeats=run // p, loop_chars=run, content_chars=n)
    except Exception:  # noqa: BLE001 — telemetry must never break a model call
        return None


#: The native finish reasons that end a call abnormally (R-147-9's two classes).
RUNAWAY_FINISHES = frozenset({"length", "repetition"})

# ---- WA-5: the local-only body copy (R-147-9: "text local-only"; LANE.09) ---------------------------------------------
# The ledger never holds text. R-147-9 allows the text of the calls it observes to survive ONLY under a local-only/
# path, so an EXTRACTION call (an extract request unit, the relation step included) that ended 'length' or 'repetition'
# with non-empty content — and (controller D-1656) one whose reply did not parse, so a malformed reply names its
# sub-cause — is copied whole — request body and content — to <root>/local-only/<UTC day>/<capture_id>.json; the row books
# the capture_id (a file name, never text). Scope by citation: only these calls (REVIEW-PRERESET MINOR-13: OI-769 /
# R-136-80 keep the general body-capture switch off; this is not it). Default ON with a kill switch, like the ledger
# itself: an observation that has to be switched on is the observation that is missing when the event happens.

#: "0" (or false/off/no) turns the body copy off; anything else, or unset, leaves it on.
RUNAWAY_CAPTURE_ENV = "KM_RUNAWAY_CAPTURE"
#: the capture root (files go under <root>/local-only/); default: the ledger root's parent / "runaway-capture"
#: (production: /srv/km/derived/runaway-capture, beside /srv/km/derived/gateway-ledger).
RUNAWAY_CAPTURE_DIR_ENV = "KM_RUNAWAY_CAPTURE_DIR"
#: files one process may write (a storm cannot fill the disk); past it nothing is copied and the ledger row books
#: capture_id null (the scalars are still booked). Counts ATTEMPTS — writes TRIED (a failed write counts), so a broken
#: disk cannot make a process retry without bound; a copy skipped by the disk floor or the day cap is NOT an attempt
#: (REVIEW-WA5-r1 r-1, OI-1188 lane s147-priv: else 200 skipped events capped a worker until its restart).
RUNAWAY_CAPTURE_MAX_ENV = "KM_RUNAWAY_CAPTURE_MAX"
RUNAWAY_CAPTURE_MAX_DEFAULT = 200
#: REVIEW-WA5 R4-3 (b): files per UTC day ACROSS processes (the day directory is counted at write time; concurrent
#: writers may overshoot by their number). The per-process cap above is reset by every restart; this one is not.
RUNAWAY_CAPTURE_DAY_MAX_ENV = "KM_RUNAWAY_CAPTURE_DAY_MAX"
RUNAWAY_CAPTURE_DAY_MAX_DEFAULT = 2000
#: REVIEW-WA5 R4-3 (a): no copy when the capture filesystem has less free space than this (the drain wake's own
#: DISK_MIN_FREE_GIB, scripts/w8-5/drain/loss_watch.py: the copy is never what drives the disk to the wake's ATTN).
RUNAWAY_CAPTURE_MIN_FREE_GIB = 20.0
RUNAWAY_CAPTURE_SCHEMA = "km.runaway_capture.v1"
#: a request body or a content longer than this many characters is not copied (booked null in the file)
RUNAWAY_CAPTURE_MAX_CHARS = 4_000_000
#: a skip or failure reason is logged at its 1st occurrence in a process and then every Nth (REVIEW-WA5 m-3 (ii))
RUNAWAY_CAPTURE_LOG_EVERY = 100
_capture_lock = threading.Lock()
_capture_counts: dict[str, int] = {"attempts": 0, "written": 0, "seq": 0}
#: reason -> occurrences in this process: plane-personal / plane-unreadable / process-cap / day-cap / disk-floor /
#: write-failed (diagnostics; the reader's missing-copy count is the alarm, REVIEW-WA5 m-3 (i))
_capture_skips: dict[str, int] = {}


def _capture_plane_corpus() -> bool:
    """REVIEW-WA5 C-1 (owner R-141b-3, R-141b-10): True only on the CORPUS plane (``km.common.db.on_corpus_plane``,
    the one shared guard; imported lazily so llm's import graph stays as it is). A personal-plane worker
    (km-workers@personal-<n>, KM_PLANE=personal) runs extract through this same client; a copy of a personal store's
    text outside /srv/km/personal/<store>/ would survive the store's purge. An unreadable plane fails closed."""
    try:
        from km.common.db import on_corpus_plane

        return on_corpus_plane()
    except Exception:  # noqa: BLE001 — an unreadable plane is never the corpus plane
        return False


def _capture_skip(reason: str, detail: str = "") -> None:
    """Count one skipped / failed copy by reason; log its 1st occurrence and every Nth (never a path or text on the
    personal plane: the plane guard returns before any path exists)."""
    with _capture_lock:
        n = _capture_skips.get(reason, 0) + 1
        _capture_skips[reason] = n
    if n == 1 or n % RUNAWAY_CAPTURE_LOG_EVERY == 0:
        logger.warning(
            "runaway capture: no body copy (%s; %d in this process)%s — the ledger row still books the scalars, "
            "capture_id null",
            reason,
            n,
            f": {detail}" if detail else "",
        )


def _capture_root() -> Path | None:
    """The capture root, or None when no copy may be written (the ledger off, or its root refused — OI-1118)."""
    # literal names in the reads: tests/lint/test_doc_lint.py derives the real KM_* names from them
    explicit = os.environ.get("KM_RUNAWAY_CAPTURE_DIR")
    if explicit:
        return Path(explicit)
    if not gateway_ledger.enabled():
        return None
    ledger_root = gateway_ledger.ledger_dir()
    if gateway_ledger.refuses_default_root(ledger_root):
        return None
    return ledger_root.parent / "runaway-capture"


def _capture_enabled() -> bool:
    return str(os.environ.get("KM_RUNAWAY_CAPTURE", "1")).strip().lower() not in (
        "0",
        "false",
        "off",
        "no",
    )


def _capture_max() -> int:
    raw = os.environ.get("KM_RUNAWAY_CAPTURE_MAX", "")
    return int(raw) if raw.isdecimal() else RUNAWAY_CAPTURE_MAX_DEFAULT


def _capture_day_max() -> int:
    raw = os.environ.get("KM_RUNAWAY_CAPTURE_DAY_MAX", "")
    return int(raw) if raw.isdecimal() else RUNAWAY_CAPTURE_DAY_MAX_DEFAULT


def _capture_free_bytes(path: Path) -> int:
    """Free bytes on the filesystem holding ``path`` (its nearest existing ancestor: the root may not exist yet)."""
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    st = os.statvfs(probe)
    return st.f_bavail * st.f_frsize


def _capture_day_count(ddir: Path) -> int:
    """Copies already in one UTC day directory (all processes; temporary files not counted)."""
    try:
        with os.scandir(ddir) as it:
            return sum(1 for e in it if e.name.endswith(".json") and not e.name.startswith("."))
    except FileNotFoundError:
        return 0


def _mkdir_private(path: Path) -> None:
    """Create ``path`` mode 0700 (REVIEW-WA5 R4-6 / m-9: the root, local-only/ and the day directory alike; a parent
    of an explicit root is created at the umask, as any directory outside the capture tree)."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass


def write_runaway_capture(record: dict[str, Any]) -> str | None:
    """Write ONE local-only body copy; return its capture_id, or None. Never raises.

    The checks, in this order (REVIEW-WA5: the plane guard precedes every other branch, the root included, so
    ``KM_RUNAWAY_CAPTURE_DIR`` cannot bypass it):
      1. the plane (C-1): a personal or unreadable plane writes NOTHING, ever;
      2. the kill switch ``KM_RUNAWAY_CAPTURE``; 3. the root (the ledger off or refused: none);
      4. the per-process cap ``KM_RUNAWAY_CAPTURE_MAX`` (attempts; read only here); 5. the free-space floor
         (:data:`RUNAWAY_CAPTURE_MIN_FREE_GIB`); 6. the per-UTC-day cap ``KM_RUNAWAY_CAPTURE_DAY_MAX`` (all processes);
      then the ATTEMPT is taken (the cap re-tested, the attempt counted and the sequence drawn in one locked step, so
      two threads cannot both pass at the cap): a floor or day-cap skip is never an attempt (REVIEW-WA5-r1 r-1).
    Every skip but the kill switch and an absent root is counted by reason and logged at its 1st and every Nth
    occurrence; a failed write logs the exception's class and errno, never its text (r-7). ``record`` carries the text (``request_body``, ``content``) and the joinable scalars; the file is
    written atomically (a temporary name, then a rename; a failed write removes its temporary file) with mode 0600,
    the root, ``local-only/`` and the day directory 0700, undecodable characters backslash-escaped."""
    if not _capture_plane_corpus():
        # REVIEW-WA5-r1 r-7: "never raises" holds here too, not only inside the try below (the skip logs)
        with contextlib.suppress(Exception):
            try:
                from km.common.db import process_plane

                reason = (
                    "plane-personal" if process_plane() == "personal" else "plane-personal-request"
                )
            except Exception:  # noqa: BLE001
                reason = "plane-unreadable"
            _capture_skip(reason)
        return None
    tmp: Path | None = None
    try:
        if not _capture_enabled():
            return None
        root = _capture_root()
        if root is None:
            return None
        with _capture_lock:
            over = _capture_counts["attempts"] >= _capture_max()
        if over:
            _capture_skip("process-cap", f"{_capture_max()} attempts ({RUNAWAY_CAPTURE_MAX_ENV})")
            return None
        free = _capture_free_bytes(root)
        if free < RUNAWAY_CAPTURE_MIN_FREE_GIB * 1024**3:
            _capture_skip(
                "disk-floor",
                f"{free / 1024**3:.1f} GiB free < {RUNAWAY_CAPTURE_MIN_FREE_GIB:.0f} GiB",
            )
            return None
        now = time.time()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        ddir = root / "local-only" / day
        if _capture_day_count(ddir) >= _capture_day_max():
            _capture_skip(
                "day-cap", f"{_capture_day_max()} copies on {day} ({RUNAWAY_CAPTURE_DAY_MAX_ENV})"
            )
            return None
        # REVIEW-WA5-r1 r-1: the attempt is taken only now, for a write that is about to be tried
        with _capture_lock:
            over = _capture_counts["attempts"] >= _capture_max()
            if not over:
                _capture_counts["attempts"] += 1
                _capture_counts["seq"] += 1
            seq = _capture_counts["seq"]
        if over:
            _capture_skip("process-cap", f"{_capture_max()} attempts ({RUNAWAY_CAPTURE_MAX_ENV})")
            return None
        for d in (root, root / "local-only", ddir):
            _mkdir_private(d)
        cid = f"{int(now * 1000)}-{os.getpid()}-{seq}"
        body = dict(record)
        for key in ("request_body", "content"):
            v = body.get(key)
            if isinstance(v, str) and len(v) > RUNAWAY_CAPTURE_MAX_CHARS:
                body[key] = None
                body[f"{key}_omitted_chars"] = len(v)
        body.update(
            schema=RUNAWAY_CAPTURE_SCHEMA,
            capture_id=cid,
            ts=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now))
            + f".{int(now * 1000) % 1000:03d}+00:00",
            epoch=round(now, 3),
            pid=os.getpid(),
            instance=os.environ.get("KM_WORKER_INSTANCE") or None,
        )
        final = ddir / f"{cid}.json"
        tmp = ddir / f".{cid}.json.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace") as fh:
            json.dump(body, fh, ensure_ascii=False)
        os.replace(tmp, final)
        tmp = None
        with _capture_lock:
            _capture_counts["written"] += 1
        return cid
    except Exception as exc:  # noqa: BLE001 — telemetry must never break a model call
        if tmp is not None:
            with contextlib.suppress(Exception):
                tmp.unlink()
        # REVIEW-WA5-r1 r-7: the class and an OSError's errno name (ENOSPC vs EACCES), never the message
        with contextlib.suppress(Exception):
            _capture_skip("write-failed", exc_shape(exc))
        return None


def runaway_capture_counts() -> dict[str, int]:
    """Diagnostics: this process's attempts / written and skips by reason."""
    with _capture_lock:
        return {**_capture_counts, **{f"skip:{k}": v for k, v in _capture_skips.items()}}


def reset_runaway_capture() -> None:
    """Tests: forget this process's capture counts, sequence and skips."""
    with _capture_lock:
        _capture_counts.update(attempts=0, written=0, seq=0)
        _capture_skips.clear()


# ---- OI-1168: the D-IMPL-13 empty-'length' re-send is booked as a RETRY of the same call ------------------------------
@dataclass
class _ResendLink:
    """OI-1168. ``generate_verbose`` / ``generate_stream`` re-send a request whose answer ended at the window
    (finish 'length') with empty content, once, at a larger budget. Before this, each send was booked as its own FINAL
    ledger row at attempt 0, so a reader counting calls counted two and could not tell the retry from a second call.

    Set for the duration of ONE such call (a ContextVar, so per thread / task): while ``resending`` is False,
    :meth:`LLMClient._record_attempt` notes each booked attempt index and books the ok row whose answer is the
    empty-'length' shape as NOT final (the caller is about to re-send it); after :meth:`begin_resend` every row of the
    re-send is booked at ``base + attempt`` (and ``base + attempts_total``), ``base`` = the first send's last attempt
    + 1. Readers that count final rows then read ONE call; ``attempt > 0`` reads the re-send as a retry.

    Two edges (REVIEW-WA5 m-7, m-10): (a) when the re-send books NO row (an ``/acquire`` failure or an abort between
    the sends: the ledger's own stated exclusion), the call has ZERO final rows and its first send reads "re-sent or
    abandoned"; (b) the first send's rows carry ``attempts_total`` = the client's attempts (3) and the re-send's
    ``base`` + 3: one call, two totals. A reader that sums tokens over FINAL rows no longer includes the empty first
    send's completion tokens (a whole budget of engine work): read the not-final ok row for it."""

    resending: bool = False
    base: int = 0
    last_attempt: int = -1

    def begin_resend(self) -> None:
        self.base = self.last_attempt + 1
        self.resending = True


_RESEND_LINK: ContextVar[_ResendLink | None] = ContextVar("km_llm_resend_link", default=None)


@dataclass(frozen=True)
class OCRResult:
    markdown: str
    conf: float | None  # exp(mean token logprob); None if the response carried no logprobs
    #: The runaway-abort signal (see LLMClient._finish_signals). ``finish_reason`` prefers
    #: vLLM's native_finish_reason ("repetition") over the value the gateway rewrites to
    #: "stop"; ``stop_reason`` is "repetition_detected" on a repetition_detection abort.
    #: Both None when the response carried no provider_specific_fields (e.g. under tests).
    finish_reason: str | None = None
    stop_reason: str | None = None
    #: W8-4 (owner decision 2026-09-19). Which leg of the dots→Qwen hybrid produced this
    #: result: ``"dots"`` (the dots layout rendered to markdown), ``"picture_reroute"``
    #: (a ``Picture`` element sent the page to the incumbent ``km-ocr``, D-IMPL-18) or
    #: ``"dots_fallback"`` (the dots body could not be read as a layout array, so the page
    #: FELL BACK to the incumbent instead of failing the OCR job). ``None`` on the
    #: incumbent-only path and on every result a caller constructs directly — which is what
    #: keeps every other constructor in the tree untouched.
    hybrid_route: str | None = None
    #: Set ONLY on ``hybrid_route == "dots_fallback"``. One of
    #: ``km.ingest.ocr.HYBRID_FALLBACK_REASONS``, the ONE enumeration site: the body is not
    #: parseable JSON, is parseable but not an array, is an array the layout reader cannot
    #: read, or (plan RUNAWAY R1) was cut at ``length`` and its text screened degenerate, so the
    #: escalate-once was skipped. That tuple's own comment says which value is which.
    hybrid_fallback_reason: str | None = None
    #: The DOTS call's own finish/stop signals at the moment of the fallback, carried here
    #: because the RETURNED result is the incumbent's and its own signals describe km-ocr.
    #: "If known": both are None when the dots response carried no provider_specific_fields.
    hybrid_dots_finish_reason: str | None = None
    hybrid_dots_stop_reason: str | None = None
    #: OI-472. Set ONLY on ``hybrid_route == "picture_reroute"``: dots' OWN reading of the page
    #: (its layout array rendered by ``dots_json_to_markdown`` and passed through
    #: ``normalize_ocr_markdown``), which the reroute used to drop. ``""`` when dots returned no
    #: text element (a whole-page ``Picture``); ``None`` when the layout reader could not render
    #: the array, and on every other route. A RECORD: it reaches canon only through the
    #: selection rule in ``km.ingest.ocr`` (``[ocr].hybrid_picture_dots_select``, default off).
    hybrid_dots_markdown: str | None = None
    #: OI-472. dots' confidence proxy for that same call — what ``PageText.ocr_conf`` carries on
    #: a page whose canon text the selection rule took from dots. ``None`` otherwise.
    hybrid_dots_conf: float | None = None
    #: OI-45 residual (1). Set ONLY on ``hybrid_route == "picture_reroute"``: every ``Picture``
    #: element's bbox AS EMITTED by dots (canvas space; a malformed value kept verbatim), in the
    #: array's order. ``None`` on every other route. A record the page loop turns into
    #: ``PageText.hybrid_dots_pictures``; crops are cut from it only under
    #: ``[figures].ocr_dots_picture``.
    hybrid_dots_pictures: tuple[Any, ...] | None = None
    #: OI-45 residual (1). The largest x / y ANY element of that same layout reaches (the per-page
    #: coordinate predicate reads every element, not only the Pictures). ``None`` when no element
    #: carries a usable bbox, and on every other route.
    hybrid_dots_extent: tuple[float, float] | None = None
    #: Plan RUNAWAY R1 (R-123-1). The SCREEN's verdict on a dots body cut at ``length`` BEFORE the
    #: escalate-once: ``normalize.detect_degenerate`` over ``km.ingest.ocr.partial_dots_text`` of the
    #: cut body — one of its own members (``"repetition"`` / ``"low-entropy"``). Set only when the
    #: screen FLAGGED the cut (the page then fell back under ``dots_layout_degenerate`` without the
    #: escalation); ``None`` on every other page. A NEW carrier, never the runaway vocabulary.
    hybrid_dots_cut_screen: str | None = None
    #: Plan RUNAWAY R2. The F6 escalation screen's verdict on a km-ocr cut LABELLED ``length``:
    #: ``detect_degenerate``'s member when it flagged the FIRST result (which is then persisted
    #: without an escalation and quarantined OCR_RUNAWAY with reason ``length`` unchanged);
    #: ``None`` otherwise. Set by ``transcribe_page_trusted`` only.
    ocr_escalation_screen: str | None = None
    #: OI-433 r1 (D-120) MAJOR-1 (a). Set ONLY on a ``dots`` page whose canon text the structured-table writer CHANGED
    #: (lever ``[ocr].dots_structured_tables`` on, at least one table written on the grid): the page's LEGACY render
    #: (``km.evalx.ocr_normalize.render_dots_page``'s ``screen_markdown``, byte-equal to the lever-off render). The
    #: runaway screens (``km.ingest.ocr._runaway_reason`` / ``_escalation_screen``) read it instead of ``markdown``, so
    #: their verdicts with the lever on equal lever-off by construction. ``None`` on every other page (the screens then
    #: read ``markdown``). NOT a ``hybrid_`` field on purpose: the F6 km-ocr retry must never carry it onto km-ocr's own
    #: text. A RECORD only: PageText is untouched (OI-11 pin), so it never reaches disk.
    screen_markdown: str | None = None
    #: OI-433 r1 MINOR-6. The per-outcome table counts of a ``dots`` page rendered with the lever on
    #: (``km.evalx.ocr_normalize.TABLE_GRID_OUTCOMES`` keys, sorted pairs; empty when no table had a rowspan); ``None``
    #: with the lever off and on every other route. Feeds the OCR job's audit row and the session counters.
    dots_table_counts: tuple[tuple[str, int], ...] | None = None


#: OI-615 / D-300: the ``EmbedInputTooLong.precheck_reason`` of a client-side aspect-ratio refusal.
VISUAL_PRECHECK_ASPECT_RATIO = "aspect_ratio_over_limit"

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _image_pixel_size(image_path: Path) -> tuple[int, int] | None:
    """``(width, height)`` in PIXELS of an image file, or None when it cannot be measured.

    A PNG (every figure crop and page render the pipeline writes) is read from its IHDR header —
    no decode. Any other format falls back to a PyMuPDF decode. Never DPI-scaled (a document
    ``rect`` is in points and its x/y resolutions may differ, so it cannot give a pixel ratio)."""
    try:
        with Path(image_path).open("rb") as fh:
            head = fh.read(24)
        if len(head) >= 24 and head[:8] == _PNG_SIGNATURE and head[12:16] == b"IHDR":
            w, h = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
            return (w, h) if w > 0 and h > 0 else None
        import fitz  # local: the PNG path above never needs it

        pix = fitz.Pixmap(str(image_path))
        return (pix.width, pix.height) if pix.width > 0 and pix.height > 0 else None
    except Exception:  # noqa: BLE001 — fail OPEN: an unmeasurable image is sent as before
        return None


def _visual_precheck(image_path: Path, model: str) -> None:
    """OI-615 / D-300: refuse, BEFORE any request, an image the visual engine is known to refuse.

    The Qwen-VL family's ``smart_resize`` raises on ``max(h, w) / min(h, w) > MAX_RATIO``
    (``km.ingest.dots_geometry``, the one copy of the constant); the engine answers that 400, but
    through the LiteLLM passthrough it arrives as a generic 500 (ING-2 S2.9: engine 400 x3, gateway
    ledger 500 x3), so the 400 -> ``EmbedInputTooLong`` mapping never sees it and the job fails.
    A ratio exactly AT the limit is sent (the engine's own comparison is strict). An image that
    cannot be measured is sent unchanged (fail open: the pre-check only removes known refusals)."""
    size = _image_pixel_size(image_path)
    if size is None:
        return
    w, h = size
    long_edge, short_edge = max(w, h), min(w, h)
    if long_edge > MAX_RATIO * short_edge:
        exc = EmbedInputTooLong(
            f"{model}: visual embed PRE-CHECKED and refused client-side for {image_path.name} "
            f"({w}x{h}) — aspect ratio {long_edge / short_edge:.1f} is over the engine's limit "
            f"{MAX_RATIO} (km.ingest.dots_geometry.MAX_RATIO); not sent. Shrinking keeps the ratio, "
            "so it cannot help."
        )
        exc.precheck_reason = VISUAL_PRECHECK_ASPECT_RATIO
        raise exc


def _image_data_uri(image_path: Path) -> str:
    mime = mimetypes.guess_type(image_path.name)[0] or "image/png"
    return f"data:{mime};base64," + base64.b64encode(Path(image_path).read_bytes()).decode()


def _check_embed_response(
    sentinel_head: list[float] | None,
    sentinel_tail: list[float] | None,
    vectors: list[list[float]],
    inputs: list[str],
    *,
    reference: list[float] | None,
    unit_norm_tol: float = 1e-3,
    sentinel_pair_cos_min: float = 0.9999,
    sentinel_cos_min: float = 0.999,
    dup_cos_max: float = 0.99999,
    dup_text_sim_exempt: float = 0.9,
) -> list[dict]:
    """Return failed-check descriptors for one embedding response (empty == clean).

    Pure so the CLI probe, the self-test, and unit tests can call it directly. numpy
    (a dependency, pinned <2 for fasttext) is used for the O(n^2 d) C3 work — at n≈66,
    d=1024 the pure-Python cost is hundreds of ms per request, which is not acceptable
    on the embed hot path.

    C1 unit norm: sentinels + real vectors within ``unit_norm_tol`` of 1.0. C2a: the two
    sentinel copies agree (cos ≥ ``sentinel_pair_cos_min``). C2b: head sentinel matches
    the pinned ``reference`` (cos ≥ ``sentinel_cos_min``) when one is supplied — skipped
    when ``reference`` is None (reference-free consistency still covered by C2a). C3:
    among vectors of DISTINCT input strings only, no pair at cos ≥ ``dup_cos_max`` (a
    slot swap that duplicates a real vector) — deduping by exact input string first is
    mandatory (identical inputs legitimately share a vector).

    Sentinel-free requests (R-122-38): pass ``sentinel_head = sentinel_tail = None``. C1 then
    runs over the real vectors only and C2a / C2b are skipped (C2a needs both copies, C2b the
    head); C3 is unchanged. The positional order of the first four parameters is pinned
    (tests/unit/test_cli_embed_pin.py) — the sentinels stay positional, never keyword-only.
    """
    import numpy as np

    failures: list[dict] = []

    def _norm(v) -> float:
        return float(np.linalg.norm(v))

    def _cos(a, b) -> float:
        na, nb = _norm(a), _norm(b)
        if na == 0.0 or nb == 0.0:
            return 0.0
        return float(np.dot(a, b) / (na * nb))

    # C1 — unit norm over the sentinels that are present + real vectors.
    sentinel_slots: list[tuple[str, list[float]]] = [
        (label, v)
        for label, v in (("sentinel_head", sentinel_head), ("sentinel_tail", sentinel_tail))
        if v is not None
    ]
    for label, v in (
        *sentinel_slots,
        *[(i, vectors[i]) for i in range(len(vectors))],
    ):
        n = _norm(v)
        if abs(n - 1.0) > unit_norm_tol:
            failures.append({"check": "unit_norm", "slot": label, "norm": round(n, 6)})

    # C2a — the two sentinel copies must agree with each other (needs both copies).
    if sentinel_head is not None and sentinel_tail is not None:
        pair_cos = _cos(sentinel_head, sentinel_tail)
        if pair_cos < sentinel_pair_cos_min:
            failures.append({"check": "sentinel_pair", "cos": round(pair_cos, 6)})

    # C2b — head sentinel must match the pinned reference (skipped when absent).
    if sentinel_head is not None and reference is not None and len(reference) == len(sentinel_head):
        ref_cos = _cos(sentinel_head, reference)
        if ref_cos < sentinel_cos_min:
            failures.append({"check": "sentinel_reference", "cos": round(ref_cos, 6)})

    # C3 — distinct input strings must not return near-identical vectors. Dedupe by exact
    # input string (identical inputs legitimately share a vector — the 4 real km.chunks
    # duplicate-text groups) BEFORE comparing.
    seen: dict[str, int] = {}
    distinct_idx: list[int] = []
    for i, s in enumerate(inputs):
        if s not in seen:
            seen[s] = i
            distinct_idx.append(i)
    if len(distinct_idx) >= 2:
        mat = np.asarray([vectors[i] for i in distinct_idx], dtype=float)
        norms = np.linalg.norm(mat, axis=1)
        norms[norms == 0.0] = 1.0
        unitd = mat / norms[:, None]
        sims = unitd @ unitd.T
        for a in range(len(distinct_idx)):
            for b in range(a + 1, len(distinct_idx)):
                c = float(sims[a, b])
                if c >= dup_cos_max:
                    # Near-twin TEXTS embedding to cos ~1.0 is physics, not slot
                    # corruption (session-18 smoke: header-prefixed table repeats /
                    # near-identical generated slide captions are DISTINCT strings).
                    # The OI-118 corruption signature is an identical vector for an
                    # UNRELATED text — so exempt textually near-identical pairs and
                    # keep flagging the rest. Computed only on flagged pairs (rare).
                    # Compare WHITESPACE-NORMALISED strings (session 47, job 824): PDF math
                    # layout yields 4-char fragments like '= \n¯' vs '=\n\n¯' — the tokenizer
                    # collapses the whitespace and the model returns ONE vector (cos 1.0,
                    # reproduced deterministically against the gateway), while difflib on the
                    # raw strings scores 0.75 < 0.9 and C3 sank the document on every attempt.
                    sa = " ".join(inputs[distinct_idx[a]].split())
                    sb = " ".join(inputs[distinct_idx[b]].split())
                    ratio = difflib.SequenceMatcher(None, sa, sb).ratio()
                    if ratio >= dup_text_sim_exempt:
                        continue
                    failures.append(
                        {
                            "check": "duplicate",
                            "i": distinct_idx[a],
                            "j": distinct_idx[b],
                            "cos": round(c, 6),
                            "text_sim": round(ratio, 4),
                        }
                    )
    return failures


def _integrity_message(model: str, failures: list[dict], start: int) -> str:
    """EmbedIntegrityError message, with a stale-reference hint when it fits (OI-116).

    The gateway's GET /v1/models carries no served-model fingerprint (only an OpenAI
    stub epoch), so a same-dim weight/quant swap cannot be distinguished from a real
    serving fault by metadata alone. When C2b (reference) is the ONLY failure — the
    sentinel pair agrees with itself but not the pin — say so, so the operator can tell
    "reload the reference" from "the endpoint is corrupting slots" in one read.
    """
    checks = {f["check"] for f in failures}
    base = (
        f"{model}: embedding integrity check failed at batch offset {start} after retry: {failures}"
    )
    if checks == {"sentinel_reference"}:
        base += (
            " — the sentinel pair agrees with itself but not the pinned reference; "
            "if the served model changed, re-run the decision (scripts/s142/embed_pin_decide.py: the floor, "
            "R-142-103), then "
            '`km embed-probe --repin --min-cos-vs-old <floor> --reason "<why>"` (OI-519), '
            "otherwise this is a real serving fault (kill switch: [embeddings] "
            "integrity_check = false)"
        )
    return base


def _usage_tokens(resp: httpx.Response) -> dict[str, Any]:
    """``{prompt_tokens, completion_tokens}`` of a JSON answer's ``usage`` block (empty when absent / unreadable)."""
    try:
        usage = resp.json().get("usage") or {}
        return {
            k: usage[k]
            for k in ("prompt_tokens", "completion_tokens")
            if isinstance(usage.get(k), int) and not isinstance(usage.get(k), bool)
        }
    except Exception:  # noqa: BLE001 — a non-JSON 2xx stores no usage
        return {}


#: OI-1323 (c2): the logical-call id and the attempt index every DISPATCHED forward carries (km-dispatch reads both).
CALL_ID_HEADER = "X-KM-Call"
CALL_ATTEMPT_HEADER = "X-KM-Attempt"
#: OI-1323 (a3): a long-ladder wait re-checks the client's abort flag this often (it also wakes on a worker stop).
TRANSIENT_POLL_S = 0.25


class LLMClient:
    """Thin OpenAI-compatible client bound to the LiteLLM gateway.

    Instantiation validates configuration only; no network call is made. ``transport``
    exists for tests (httpx.MockTransport) — production code never passes it.
    """

    def __init__(
        self,
        config: Config | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        purpose: str | None = None,
        rerank_identity_reader: Callable[[str, str, str], list[dict]] | None = None,
    ) -> None:
        #: Session 111 lane rr: per-client override of the module-level rerank identity reader
        #: (``km.common.llm.rerank_identity_reader``); ``None`` uses the module's at call time.
        self._rerank_identity_reader = rerank_identity_reader
        #: OI-363: the gateway-ledger ``purpose`` stamped on EVERY record this client writes,
        #: for callers that are not one of the 45 workers (no ``KM_WORKER_INSTANCE`` → no
        #: ``stage``). An ATTRIBUTE, not the ``gateway_ledger.purpose()`` ContextVar, because
        #: the callers that need it fan out over thread pools the ContextVar never reaches. An
        #: enclosing ``purpose()`` block, where visible, is more specific and wins. Validated
        #: HERE, at construction, and READ-ONLY afterwards (the ``purpose`` property has no
        #: setter), so the request path never validates and a bad tag can only fail the caller.
        self._purpose: str | None = (
            None if purpose is None else gateway_ledger.validate_purpose(purpose)
        )
        self.config = config or load_config()
        self.base_url = self.config.llm_base_url
        self.api_key = self.config.llm_api_key
        #: sleeps between attempts; len+1 == total attempts (×3). Tests set (0, 0).
        self.retry_backoff_s: tuple[float, ...] = (1.0, 2.0)
        #: OI-1323 (a): the JOB-BOUND transient ladder, ``[llm.transient_retry]`` read ONCE per client off the RAW
        #: toml (km.toml-only; CODE DEFAULT off). It replaces ``retry_backoff_s`` on :meth:`_post` only for a client a
        #: claimed job owns (``job_bound(self.dispatch_ctx)``) and only while ``retry_backoff_s`` allows a retry at all
        #: (a probe's ``()`` stays one attempt). Unbound callers (km-api, eval drivers) and the stream twin keep
        #: ``retry_backoff_s`` byte-for-byte. Malformed raises here.
        self.transient: TransientRetry = load_transient_retry(
            getattr(self.config, "toml", None), strict=False
        )
        #: the jitter draw (per client; tests seed it).
        self.transient_rng = random.Random()
        #: TEST SEAM ONLY: replaces the long ladder's interruptible wait (called with the drawn pause, in seconds).
        self.transient_sleep: Callable[[float], None] | None = None
        #: OI-1323 (b): the per-job CALL JOURNAL (km.common.call_journal), set by ``run_job`` for a corpus job of a
        #: journaled stage — like ``dispatch_ctx``, an attribute of the per-job client. None = no journal (every caller
        #: outside a journaled job, every embed / OCR / stream call).
        self.journal: CallJournal | None = None
        #: OI-102: when set, every request goes to the dispatcher instead of the gateway and
        #: carries a ticket. Unset (Part A dark) the client behaves exactly as it always has —
        #: same base URL, no /acquire, no ticket header.
        self.dispatch_url: str | None = self.config.dispatch_url
        #: Set per JOB by ``run_job`` (task 8). An attribute, not a ContextVar: one client
        #: serves one job, and fan-out threads must NOT inherit a heartbeat they cannot run.
        self.dispatch_ctx: DispatchContext | None = None
        self._dispatch = load_params(self.config.toml)
        self._inflight = InflightRegistry()
        #: Set by ``abort_inflight`` (dispatcher clients only) and never cleared: this client
        #: belongs to a job that is being torn down, so no later acquire may succeed on it.
        #: Plain bool — CPython attribute writes are atomic and the flag is one-way. A racing
        #: fan-out thread lands in exactly one of three states, and each has its own stop:
        #: before /acquire (the pre-check in ``_acquire_slot`` raises), inside acquire()'s long
        #: poll (the post-acquire RE-check releases the grant and raises — its wid holds no
        #: ticket, so the drain cannot reach it), or already forwarding (its ticket is in the
        #: registry the abort drains, and the dispatcher cancels the forward on /release).
        self._aborted = False
        #: The engine the dispatcher actually routed the last call to (``X-KM-Endpoint``),
        #: PER THREAD — see the ``last_endpoint`` property.
        self._endpoint_local = threading.local()
        self.last_endpoint = None
        #: The ``usage`` block of THIS thread's last /chat/completions response — see the
        #: ``last_usage`` property. Observability only; nothing in the pipeline reads it.
        #: Set by ``_chat`` only — ``_stream_chat`` never touches it, so after a streamed call
        #: on the same thread the value is the PREVIOUS non-streamed call's (fold verification N-3).
        self._usage_local = threading.local()
        self.last_usage = None
        #: OI-392: the per-JOB model-request accumulator. An INSTANCE attribute, lock-protected
        #: inside itself, deliberately NOT thread-local: ``last_usage``/``last_endpoint`` are
        #: thread-local because each fan-out thread reads its OWN last call, but this is the
        #: opposite question — the SUM over the job — and a thread-local version would record one
        #: of extract's 16 threads and drop the other 15. ``run_job`` reads it at commit time.
        self.job_usage = JobUsage()
        #: OI-392's body-capture lever, read ONCE per client off the RAW toml (km.toml-only; the
        #: `semantic_producer` insulation pattern). CODE DEFAULT FALSE. Per-process, so a flip
        #: reaches a worker only through the full restart — i.e. a deploy, exactly as intended.
        self.timeline_policy = load_timeline_policy(getattr(self.config, "toml", None))
        #: Plan TIMEOUT row 2: ``[llm.deadline]`` + the gateway mirror, read ONCE per client off
        #: the RAW toml (km.toml-only; CODE DEFAULT enabled = false). A malformed table raises
        #: here, loudly, rather than silently deriving nothing or everything.
        self.deadline_params: DeadlineParams = load_deadline_params(
            getattr(self.config, "toml", None)
        )
        #: OI-750: ``[llm.deadline_observe]`` (km.toml-only; CODE DEFAULT off), read ONCE per client. Consulted
        #: only for an OBSERVE-mode grant (retrieval phase) on a listed alias; a malformed table raises here.
        self.observe_params: ObserveDeadlineParams = load_observe_params(
            getattr(self.config, "toml", None)
        )
        #: R-137-3: ``[llm.km_generate].thinking_token_budget`` read ONCE per client (km.toml-only); a
        #: malformed value raises here. Per-process: a change reaches a worker only through a restart.
        self.km_generate_thinking_budget: int | None = km_generate_thinking_budget(
            getattr(self.config, "toml", None)
        )
        #: OI-799: the per-model reasoning profile table (km.common.reasoning), read ONCE per client off the RAW toml
        #: (km.toml-only ``[llm.reasoning]``; absent = the code default, which is today's wire). Malformed raises here.
        self.reasoning_table: ReasoningTable = load_reasoning_table(
            getattr(self.config, "toml", None)
        )
        #: TEST / REHEARSAL HOOK ONLY (r10-ctl MINOR-1): replaces the rate (and optionally the
        #: margins) ``_post`` feeds ``derive_limits`` on THIS client. No production path sets it.
        self.deadline_override: DeadlineOverride | None = None
        self._client = httpx.Client(
            timeout=DEFAULT_TIMEOUT, limits=CLIENT_LIMITS, transport=transport
        )
        if transport is not None:
            # OI-1118 / D-890 (b): an injected transport is a test or probe, never a real gateway attempt; its
            # records must never reach the production ledger root (a redirected root is still written).
            gateway_ledger.refuse_default_in_process()

    @property
    def purpose(self) -> str | None:
        """The constructor-validated gateway-ledger purpose tag (OI-363). Read-only: a tag set
        after construction would bypass validation, so there is deliberately no setter."""
        return self._purpose

    @property
    def last_endpoint(self) -> str | None:
        """The engine THIS thread's last call was routed to (``X-KM-Endpoint``), or None.

        THREAD-LOCAL on purpose (task 10 review). One ``LLMClient`` serves one JOB, and under
        the dispatcher extract fans a document's batches out over 16 threads on that single
        client; each fan-out thread reads this immediately after its own call to attribute its
        batch to an engine. A plain instance attribute would hold whichever thread wrote last,
        so the attribution would be scrambled rather than merely stale. Threads that have made
        no call (the constructing thread, a fresh pool thread) read None.
        """
        return getattr(self._endpoint_local, "endpoint", None)

    @last_endpoint.setter
    def last_endpoint(self, value: str | None) -> None:
        self._endpoint_local.endpoint = value

    @property
    def last_usage(self) -> dict | None:
        """The ``usage`` block of THIS thread's last ``/chat/completions`` response, or None.

        Observability only — it changes no request and no return value, and no pipeline code
        reads it. It exists because output-TOKEN counts are the unit several questions are
        actually posed in: ``[ocr].repetition_detection.min_count`` is 120 TOKENS and
        ``[ocr].max_tokens`` is 4096, so "did this page nearly hit the budget?" cannot be
        answered from a character count, and a script that tokenizes densely per visual line
        (Han) can sit near the cap while looking short (E9 B2 / D3 VI-7).

        THREAD-LOCAL for exactly the reason ``last_endpoint`` is: extract fans one document's
        batches over 16 threads on a single client, and each thread reads this straight after
        its own call. Threads that have made no call read None. It is CLEARED (set to None)
        whenever a response carries no usable ``usage``, so a stale block can never be
        attributed to a later call.
        """
        return getattr(self._usage_local, "usage", None)

    @last_usage.setter
    def last_usage(self, value: dict | None) -> None:
        self._usage_local.usage = value

    def require_ready(self) -> None:
        if not self.base_url:
            raise LLMConfigError("KM_LLM_BASE_URL is not set (env or /etc/km/env).")
        if not self.api_key:
            raise LLMConfigError("KM_LLM_API_KEY is not set (env or /etc/km/env).")

    @staticmethod
    def valid_model(name: str) -> bool:
        return name in MODEL_NAMES

    def close(self) -> None:
        self._client.close()

    # ------------------------------------------------------------- transport

    @property
    def _openai_base(self) -> str:
        """The OpenAI-compatible route base, e.g. http://litellm:4000/v1.

        With a dispatcher configured this is the DISPATCHER's route base: it forwards every
        path in ``km.dispatch.server.FORWARD_PATHS`` (including the ``/vllm/*`` passthrough
        reached via :attr:`_gateway_root`) to the same gateway, so nothing downstream of here
        changes shape — only the host does.
        """
        if self.dispatch_url:
            return self.dispatch_url.rstrip("/")
        return (self.base_url or "").rstrip("/")

    @property
    def _gateway_root(self) -> str:
        """The gateway root (no /v1) — home of the /vllm/* passthrough (D-IMPL-12)."""
        base = self._openai_base
        return base[: -len("/v1")] if base.endswith("/v1") else base

    @staticmethod
    def _ledger_route(url: str) -> str:
        """The path component of a gateway URL — the ledger's route key.

        Path only: the host is per-deployment (and moves between the LXC gateway and a cloud
        ingress during the R14/R15 cloud phase), while ``/v1/chat/completions`` vs
        ``/v1/embeddings`` vs ``/vllm/embeddings`` vs ``/rerank`` is the durable distinction a
        census needs. A URL is never recorded whole — it can carry query material.
        """
        try:
            return httpx.URL(url).path
        except Exception:  # noqa: BLE001 — telemetry must never break a model call
            return "?"

    def _record_attempt(
        self,
        *,
        model: str,
        route: str,
        outcome: str,
        attempt: int,
        attempts_total: int,
        final: bool,
        started: float,
        status: int | None = None,
        resp: httpx.Response | None = None,
        error: str | None = None,
        ttfb_ms: float | None = None,
        ttft_ms: float | None = None,
        stream: bool = False,
        granted: float | None = None,
        ticket: Ticket | None = None,
        limits: Limits | None = None,
        empty_length: bool | None = None,
        backoff_ms: float | None = None,
    ) -> None:
        """Book one gateway attempt in the OI-179 ledger. Never raises, never blocks a call.

        OI-1168: inside a call that may re-send an empty-'length' answer (:class:`_ResendLink`), the attempt index,
        ``attempts_total`` and ``final`` are adjusted here (:meth:`_resend_adjust`) — the SAME values go to the ledger
        row and to the per-job usage note. ``empty_length`` is the stream path's own reading of that shape (a streamed
        body is never parsed here); a non-stream row reads it from the parsed choice.

        WA-5 (R-147-9): an extraction row that ended 'length' or 'repetition' with content gets its local-only body
        copy (:func:`write_runaway_capture`) and books the copy's ``capture_id``.

        ``granted`` is the monotonic clock AT THE ``/acquire`` GRANT, and it is not the same thing
        as ``started``: ``started`` is taken BEFORE ``_acquire_slot``, so the ledger's
        ``latency_ms`` includes the QUEUEING WAIT while the slot itself is only held for the
        forward. Occupancy computed from ``latency_ms`` would overcount slot-seconds by the queueing
        time, which is largest exactly when an engine is saturated — i.e. the bias would be worst
        where the reading matters (OI-392 / lane P C8). ``ticket`` carries the engine the dispatcher
        PLACED this request on, known at the grant rather than from the response header.

        The whole call is wrapped defensively even though
        :func:`km.common.gateway_ledger.record_attempt` already swallows: this module is in all
        45 workers' import graph, and a telemetry helper that can raise on the request path is
        the failure mode the ledger exists to make *less* likely, not more.
        """
        try:
            # OI-363 / OI-392: stamp the join keys from the per-JOB DispatchContext that
            # ``run_job`` already populates (stage / job_id / doc_id). ONE writer, no call-site
            # edits, and a record written outside a job simply carries nulls. Without this the
            # ledger is per-process JSONL with no key into the corpus — which is precisely why the
            # per-document timeline needed a DB carrier of its own.
            ctx = self.dispatch_ctx
            doc_id = ctx.doc_id if ctx is not None else None
            job_id = ctx.job_id if ctx is not None else None
            # XBATCH 6A (session 120, R-120-4): ONE end clock shared by the per-job usage note and
            # the ledger booking, so busy_ms <= latency_ms holds BY CONSTRUCTION (two clock reads
            # would let the ledger's busy exceed its own latency by microseconds). busy_ms runs
            # grant -> end (it includes client<->gateway transit: a CONSERVATIVE margin reading),
            # wait_ms start -> grant; both null when there was no grant.
            end = time.monotonic()
            latency_ms = (end - started) * 1000.0
            busy_ms: float | None = None
            wait_ms: float | None = None
            if granted is not None:
                busy_ms = max(0.0, (end - granted) * 1000.0)
                wait_ms = max(0.0, (granted - started) * 1000.0)
            choice_box: list[dict] = []
            outcome_fields = self._outcome_fields(
                model=model,
                route=route,
                outcome=outcome,
                resp=resp,
                stream=stream,
                choice_out=choice_box,
            )
            choice = choice_box[0] if choice_box else None
            final, attempt, attempts_total = self._resend_adjust(
                final=final,
                attempt=attempt,
                attempts_total=attempts_total,
                outcome=outcome,
                choice=choice,
                empty_length=empty_length,
            )
            capture_id = self._runaway_capture(
                outcome=outcome,
                stream=stream,
                model=model,
                resp=resp,
                choice=choice,
                fields=outcome_fields,
                doc_id=doc_id,
                job_id=job_id,
                engine=ticket.endpoint if ticket is not None and ticket.holds_slot else None,
            )
            # OI-750: a completed ok observe-mode call on a listed alias feeds the process-wide live book
            # (completion_tokens / busy_s — the busy the ledger books, grant -> end). Streams carry no
            # completion_tokens here (_outcome_fields reads only non-stream bodies), so they never feed it.
            if outcome == "ok" and busy_ms is not None and self._observe_applies(ticket, model):
                observe_note(
                    model,
                    self.deadline_params,
                    self.observe_params,
                    completion_tokens=outcome_fields.get("completion_tokens"),
                    busy_s=busy_ms / 1000.0,
                )
            upstream = None
            resp_bytes = None
            req_bytes = None
            if resp is not None:
                upstream = gateway_ledger.upstream_headers(resp.headers)
                length = resp.headers.get("content-length")
                resp_bytes = int(length) if length and length.isdecimal() else None
                req_len = resp.request.headers.get("content-length") if resp.request else None
                req_bytes = int(req_len) if req_len and req_len.isdecimal() else None
            self._usage_note_attempt(
                model=model,
                outcome=outcome,
                latency_ms=latency_ms,
                busy_ms=busy_ms,
                wait_ms=wait_ms,
                ticket=ticket,
                resp=resp,
                final=final,
                attempt=attempt,
            )
            # An enclosing ``purpose()`` block already set (and validated) the ContextVar; else
            # stamp the constructor-validated client tag WITHOUT re-validating (review r1 MINOR 1).
            # Plan TIMEOUT row 1e: the ENGINE is the ticket's placed engine ONLY when the ticket
            # holds a slot (admit mode). An observe-mode grant carries the MODEL ALIAS in
            # ``endpoint`` (dispatch/server.py's observe answer; client.py builds Ticket.endpoint
            # from it), so booking it would name "km-generate" as an engine on every retrieval
            # row. An EXEMPT admit-mode grant holds a real ticket and books its placed engine.
            engine = ticket.endpoint if ticket is not None and ticket.holds_slot else None
            deadline_fields: dict[str, Any] = limits.ledger_fields() if limits is not None else {}
            outer = gateway_ledger._purpose.get()
            with (
                gateway_ledger.request_context(doc_id=doc_id, job_id=job_id),
                gateway_ledger.validated_purpose(self._purpose)
                if outer is None and self._purpose
                else contextlib.nullcontext(),
            ):
                self._book_attempt(
                    model=model,
                    route=route,
                    outcome=outcome,
                    attempt=attempt,
                    attempts_total=attempts_total,
                    final=final,
                    latency_ms=latency_ms,
                    busy_ms=busy_ms,
                    wait_ms=wait_ms,
                    status=status,
                    ttfb_ms=ttfb_ms,
                    ttft_ms=ttft_ms,
                    error=error,
                    req_bytes=req_bytes,
                    resp_bytes=resp_bytes,
                    upstream=upstream,
                    stream=stream,
                    engine=engine,
                    capture_id=capture_id,
                    backoff_ms=backoff_ms,
                    **deadline_fields,
                    **outcome_fields,
                )
        except Exception as exc:  # noqa: BLE001 — telemetry must never break a model call
            logger.warning("gateway ledger: attempt record failed (swallowed): %s", exc)

    @staticmethod
    def _is_empty_length(choice: dict) -> bool:
        """D-IMPL-13's re-send predicate: the OpenAI ``finish_reason`` is ``length`` and the content is empty or
        whitespace. ONE definition: ``generate_verbose`` re-sends on it and :meth:`_resend_adjust` books on it, so
        the row booked not-final is exactly the row the caller re-sends."""
        content = (choice.get("message") or {}).get("content") or ""
        return choice.get("finish_reason") == "length" and not content.strip()

    @classmethod
    def _resend_adjust(
        cls,
        *,
        final: bool,
        attempt: int,
        attempts_total: int,
        outcome: str,
        choice: dict | None,
        empty_length: bool | None,
    ) -> tuple[bool, int, int]:
        """OI-1168 — ``(final, attempt, attempts_total)`` for this row under the active :class:`_ResendLink`.

        No link (every call but ``generate_verbose`` / ``generate_stream``): unchanged. First send: the attempt index
        is noted, and a FINAL ok row of the empty-'length' shape is booked NOT final (the caller re-sends it). Re-send:
        every row is shifted by the link's base. Never raises: an odd shape books the row unchanged."""
        try:
            link = _RESEND_LINK.get()
            if link is None:
                return final, attempt, attempts_total
            if link.resending:
                return final, link.base + attempt, link.base + attempts_total
            link.last_attempt = attempt
            if final and outcome == "ok":
                empty = (
                    empty_length
                    if empty_length is not None
                    else (choice is not None and cls._is_empty_length(choice))
                )
                if empty:
                    return False, attempt, attempts_total
        except Exception:  # noqa: BLE001 — telemetry must never break a model call
            pass
        return final, attempt, attempts_total

    @classmethod
    def _runaway_capture(
        cls,
        *,
        outcome: str,
        stream: bool,
        model: str,
        resp: httpx.Response | None,
        choice: dict | None,
        fields: dict[str, Any],
        doc_id: Any,
        job_id: Any,
        engine: str | None,
    ) -> str | None:
        """WA-5 — the local-only body copy of an EXTRACTION call (an extract request unit, the relation step included)
        that ended 'length' or 'repetition', or (D-1656) whose reply did not parse, with non-empty content; its
        capture_id, or None. Never raises (see :func:`write_runaway_capture`)."""
        try:
            if outcome != "ok" or stream or resp is None or choice is None:
                return None
            # R-147-9's two abnormal ends, and (D-1656) a reply that did not parse whatever its finish
            if fields.get("finish_reason") not in RUNAWAY_FINISHES and fields.get(
                "reply_parse"
            ) not in ("did-not-parse", "no-chunks"):
                return None
            unit = gateway_ledger._unit.get()
            if not cls._is_extract_unit(unit):
                return None
            message = choice.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, str) or not content.strip():
                return None
            request_body: str | None = None
            try:
                # httpx raises (RuntimeError) on a response built without a request: caught here
                request_body = resp.request.content.decode("utf-8", errors="replace")
            except Exception:  # noqa: BLE001 — a missing request body still copies the content
                request_body = None
            upstream = gateway_ledger.upstream_headers(resp.headers) or {}
            record = {
                "doc_id": doc_id,
                "job_id": job_id,
                "unit": unit,
                "model": model,
                "engine": engine or upstream.get("x-km-endpoint"),
                "call_id": upstream.get("x-litellm-call-id"),
                "api_base": upstream.get("x-litellm-model-api-base"),
                **{
                    k: fields.get(k)
                    for k in (
                        "finish_reason",
                        "stop_reason",
                        "prompt_tokens",
                        "completion_tokens",
                        "cut_screen",
                        "cut_screen_run_tokens",
                        "content_chars",
                        "loop_period_chars",
                        "loop_period_tokens",
                        "loop_repeats",
                        "loop_chars",
                        "reply_parse",
                    )
                },
                "request_body": request_body,
                "content": content,
            }
            return write_runaway_capture(record)
        except Exception as exc:  # noqa: BLE001 — telemetry must never break a model call
            logger.warning("runaway capture: skipped (swallowed): %s", exc)
            return None

    @classmethod
    def _outcome_fields(
        cls,
        *,
        model: str | None = None,
        route: str,
        outcome: str,
        resp: httpx.Response | None,
        stream: bool,
        choice_out: list[dict] | None = None,
    ) -> dict[str, Any]:
        """XBATCH 6A group 1 — the call's OUTCOME as five scalars, or nulls. Never raises.

        Read ONLY from an ok, non-stream ``/chat/completions`` response: a SECOND ``resp.json()``
        on a body ``_chat`` parses again (measured 0.224 ms on a 137 kB body,
        eval/reports/session-119/lanes/xbatch/probes/p20_json_parse_cost.out). The ledger's "no
        bodies" rule is AMENDED BY CITATION to exactly this (R-120-4 on packet Q3): finish/stop
        reason and token counts, scalars read from the body, never body text — and
        :func:`km.common.gateway_ledger.record_attempt` type-checks each one again. The finish
        reason is the NATIVE one (:meth:`_finish_signals`): the gateway rewrites a vLLM repetition
        abort to ``"stop"``, so the top-level value would misfile every runaway as clean. A
        streamed body is never read here (it is consumed by the stream loop); embeddings and rerank
        carry no finish reason.

        Plan WATCH Row 4 commit 4 (R-122-16 signal 2): the fifth scalar ``cut_screen`` — an ENUM
        verdict, never body text (the R-120-4 amendment extended by one scalar) — is set ONLY when
        the native finish reason is ``"length"``; see :meth:`_cut_screen` (R-143-61: an extract
        request unit, read from the ledger's own unit ContextVar, selects the extraction screen,
        which also books the sixth scalar ``cut_screen_run_tokens``: the analyzer's longest
        low-novelty run in tokens, an int, null on every other row). Null otherwise.

        WA-5 (OI-1173, owner R-147-9; the R-120-4 / R-122-16 scalar amendment extended by citation): on a row whose
        native finish reason is ``length`` or ``repetition`` (:data:`RUNAWAY_FINISHES`), ``content_chars`` (the
        content's length in characters, 0 when empty) and, when :func:`tail_loop` finds a verbatim loop at the end of
        the RAW content (never the ``strip()``-ed text a caller gets — a whitespace loop would vanish), its
        ``loop_period_chars``, ``loop_period_tokens`` (:meth:`TailLoop.period_tokens`, an estimate), ``loop_repeats``
        and ``loop_chars``: counts only, never text; null on every other row. ``choice_out`` (optional) receives the
        parsed ``choices[0]`` so :meth:`_record_attempt` reads it without a third parse of the body.

        D-1656 (controller; W1-2 B4 / OI-1060): on EVERY reply of an extraction request (an extract unit: claim passes,
        sub-requests and the relation step), ``reply_parse`` — :meth:`_reply_parse`'s enum (parsed / empty /
        did-not-parse / no-chunks), so a stop-ended reply that fails to parse is its own visible class beside its
        ``completion_tokens``; null on every other row.
        """
        nulls: dict[str, Any] = {
            "finish_reason": None,
            "stop_reason": None,
            "prompt_tokens": None,
            "completion_tokens": None,
            "cut_screen": None,
            "cut_screen_run_tokens": None,
            "content_chars": None,
            "loop_period_chars": None,
            "loop_period_tokens": None,
            "loop_repeats": None,
            "loop_chars": None,
            "reply_parse": None,
        }
        if outcome == "ok" and not stream and resp is not None and route == DECIDE_ROUTE_PATH:
            # Session 142 lane d3-plumb: the d3 route decodes nothing, so its one scalar is the engine-reported
            # INPUT token count (state tokens x questions), booked as prompt_tokens. completion_tokens stays null
            # on purpose: a zero would read as a decode sample to anything that divides by it.
            try:
                usage = resp.json().get("usage")
                n = usage.get("input_tokens") if isinstance(usage, dict) else None
                ok = isinstance(n, int) and not isinstance(n, bool) and n >= 0
                return {**nulls, "prompt_tokens": n if ok else None}
            except Exception:  # noqa: BLE001 — telemetry must never break a model call
                return nulls
        if outcome != "ok" or stream or resp is None or not route.endswith("/chat/completions"):
            return nulls
        try:
            payload = resp.json()
            if not isinstance(payload, dict):
                return nulls
            out = dict(nulls)
            choices = payload.get("choices")
            loop: TailLoop | None = None
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                if choice_out is not None:
                    choice_out.append(choices[0])
                finish, stop = cls._finish_signals(choices[0])
                out["finish_reason"] = finish
                out["stop_reason"] = stop
                unit = gateway_ledger._unit.get()
                if cls._is_extract_unit(unit):
                    out["reply_parse"] = cls._reply_parse(choices[0])
                if finish == "length":
                    if cls._is_extract_unit(unit):
                        verdict, run_tokens = cls._extract_cut_screen(choices[0])
                        out["cut_screen"] = verdict
                        out["cut_screen_run_tokens"] = run_tokens
                    else:
                        out["cut_screen"] = cls._cut_screen(model, choices[0], unit)
                if finish in RUNAWAY_FINISHES:
                    message = choices[0].get("message")
                    content = message.get("content") if isinstance(message, dict) else None
                    if isinstance(content, str):
                        out["content_chars"] = len(content)
                        loop = tail_loop(content)  # never raises
            usage = payload.get("usage")
            if isinstance(usage, dict):
                out["prompt_tokens"] = usage.get("prompt_tokens")
                out["completion_tokens"] = usage.get("completion_tokens")
            if loop is not None:
                out["loop_period_chars"] = loop.period_chars
                out["loop_period_tokens"] = loop.period_tokens(out["completion_tokens"])
                out["loop_repeats"] = loop.repeats
                out["loop_chars"] = loop.loop_chars
            return out
        except Exception:  # noqa: BLE001 — telemetry must never break a model call
            return nulls

    @staticmethod
    def _cut_screen(model: str | None, choice: dict, unit: str | None = None) -> str:
        """Plan WATCH Row 4 commit 4 — classify ONE length-cut body. Never raises; never None.

        ``km-ocr-dots`` -> ``detect_degenerate(partial_dots_text(content))``; ``km-ocr`` ->
        ``detect_degenerate(content)``; an EXTRACTION request (``unit`` an extract unit: claim
        passes, bisected/requeried sub-requests, the relation step — see
        :meth:`_extract_cut_screen`) -> the OI-608 response analyzer's reason family; every other
        call (synthesis, the support judge, resolve, an untagged extract-alias call, …) ->
        ``"unscreened"``: no screen has been measured on that output (R-122-16 — not
        approximated; amended for extract units only by R-143-61). Both OCR arms use the runaway
        plan's functions, IMPORTED, never copied, so this
        per-CALL verdict and the stage's per-PAGE ``hybrid_dots_cut_screen`` agree by
        construction on one body. Drift is not a member (R-123-1, "Repetition only"). The
        model is the client's name — exact for the OCR family, whose capabilities have one
        engine each. A screen verdict of None books ``"none"`` (screened, nothing found).
        An EMPTY-string content length cut on an OCR alias therefore books ``"none"`` (the
        D-IMPL-13 budget-exhaustion shape, not a runaway).

        The imports are LAZY and per arm: ``km.ingest.ocr`` imports this module at load, and a
        km-ocr cut needs only ``km.ingest.normalize``. A body with no string content, an import
        failure or a screen exception books ``"unscreened"`` — telemetry never breaks a call,
        and a length row never carries null (the watcher names a null as a contract break).
        """
        # _outcome_fields routes extract units to _extract_cut_screen itself (it also needs the run
        # length), so this branch is unreachable from the ledger path; it keeps a DIRECT caller of
        # _cut_screen with an extract unit on the same verdict instead of a silent "unscreened".
        if LLMClient._is_extract_unit(unit):
            return LLMClient._extract_cut_screen(choice)[0]
        if model not in ("km-ocr", "km-ocr-dots"):
            return "unscreened"
        try:
            message = choice.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, str):
                return "unscreened"
            from km.ingest import normalize

            if model == "km-ocr-dots":
                from km.ingest.ocr import partial_dots_text

                content = partial_dots_text(content)
            verdict = normalize.detect_degenerate(content)
            return verdict if verdict is not None else "none"
        except Exception:  # noqa: BLE001 — telemetry must never break a model call
            return "unscreened"

    @staticmethod
    def _reply_parse(choice: dict) -> str:
        """D-1656 — the parse outcome of ONE extraction reply, as an enum (never text). Never raises.

        It mirrors the extraction's own read of a reply (``km.claims.unit_extract.translate_answer``, the relation
        step and ``unit_extract_xp1.translate_answer``: ``json.loads(raw)["chunks"]`` must be a mapping, ``raw`` the
        stripped content): ``"parsed"`` — it is; ``"empty"`` — no content (or whitespace only: the D-IMPL-13 shape);
        ``"did-not-parse"`` — the content is not JSON (a cut or looping body, a malformed reply), or not a string;
        ``"no-chunks"`` — valid JSON without a ``chunks`` mapping. Which of the two a malformed reply is, is the
        sub-cause the ledger could not name before (W1-2 B4: two stop-ended relation-step replies)."""
        try:
            message = choice.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if content is None:
                return "empty"
            if not isinstance(content, str):
                return "did-not-parse"
            raw = content.strip()
            if not raw:
                return "empty"
            try:
                parsed = json.loads(raw)
            except ValueError:
                return "did-not-parse"
            got = parsed.get("chunks") if isinstance(parsed, dict) else None
            return "parsed" if isinstance(got, dict) else "no-chunks"
        except Exception:  # noqa: BLE001 — telemetry must never break a model call
            return "did-not-parse"

    @staticmethod
    def _is_extract_unit(unit: str | None) -> bool:
        """R-143-61: an extraction request (claim passes, sub-requests, the relation step) by its ledger unit."""
        return unit is not None and unit.startswith(gateway_ledger.EXTRACT_UNIT_PREFIX)

    @staticmethod
    def _extract_cut_screen(choice: dict) -> tuple[str, int | None]:
        """R-143-61 — classify ONE extraction length-cut body for the ledger: ``(verdict, run_tokens)``.
        Never raises; the verdict is never None.

        OBSERVABILITY ONLY: the verdict is booked on the ledger row and read by nothing on the
        call path (retries, bisects and salvage are untouched). The screen is the EXISTING OI-608
        response analyzer (``km.ingest.response_analyzer.analyze``, kind ``"text"``), IMPORTED,
        never copied or edited — ``figure_analyzer_validated`` hashes that module's bytes. Not
        ``normalize.detect_degenerate``: its whole-body zlib ratio cannot see a loop that fills
        only the TAIL of a dense 30K-token JSON body (pinned by the known-worse test); the
        analyzer's 4-gram novelty run and its last-quarter zlib arm can.

        The value is the analyzer's REASON FAMILY (the text before ``:``), never the reason
        string (which carries counts) and never body text:

        * ``"repetition"`` / ``"low-entropy"`` — a verbatim loop / near-perfectly compressible
          tail: a RUNAWAY (the same members, and meaning, as the OCR arms').
        * ``"incrementing-drift"`` — the ONLY firing reason is a constant-step counter run. On
          unit-indexed output that is AMBIGUOUS: a counter loop (``item 1, item 2, …``) and a
          legitimate run of empty units (``"u201": {"verdict": "none", "claims": []}``, one per
          unit by the schema) look the same to the analyzer, so it is never read as runaway.
        * ``"none"`` — screened, and this UNCERTIFIED screen (OI-608) found no loop: the cut is
          READ as long content, which is not proof that it was long content.
        * ``"unscreened"`` — no string content, EMPTY or whitespace-only content (a budget spent
          with no visible output is neither a loop nor long content; the OCR arms book
          ``"none"`` there), an import failure or an analyzer exception.

        Precedence when several reasons fire: repetition, then low-entropy, then drift.

        ``run_tokens`` is the analyzer's own feature ``run_tokens`` (its longest run of
        low-novelty 32-token blocks, in word tokens; 0 = none), booked as a number with NO
        threshold applied here, so a reader can split the ambiguous ``incrementing-drift``
        member offline. It does NOT separate the two by itself: a long counter runaway fills
        thousands of tokens, but so can a long legitimate tail of empty units (a synthesized
        3,000-unit tail reached 11,968), so any split threshold needs measurement first (the
        analyzer is uncertified, OI-608). None when the analyzer did not compute it (short
        text) or did not run.
        """
        try:
            message = choice.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, str) or not content.strip():
                return "unscreened", None
            from km.ingest import response_analyzer

            v = response_analyzer.analyze(content, kind="text")
            rt = v.features.get("run_tokens")
            run_tokens = (
                rt if isinstance(rt, int) and not isinstance(rt, bool) and rt >= 0 else None
            )
            families = {r.split(":", 1)[0] for r in v.reasons}
            if "repetition" in families:
                return "repetition", run_tokens
            if "low-entropy" in families:
                return "low-entropy", run_tokens
            if "incrementing_drift" in families:
                return "incrementing-drift", run_tokens
            # a family this screen does not know books unscreened, never a guess
            return ("none" if not families else "unscreened"), run_tokens
        except Exception:  # noqa: BLE001 — telemetry must never break a model call
            return "unscreened", None

    def _usage_note_attempt(
        self,
        *,
        model: str,
        outcome: str,
        latency_ms: float,
        busy_ms: float | None,
        wait_ms: float | None,
        ticket: Ticket | None,
        resp: httpx.Response | None,
        final: bool,
        attempt: int,
    ) -> None:
        """Feed the per-job accumulator (OI-392). Never raises — it is on the request path.

        THE ENGINE KEY, in priority order, and why:

        1. ``ticket.endpoint`` when the ticket HOLDS A SLOT. The dispatcher names the engine at the
           ``/acquire`` GRANT (``dispatch/server.py`` answers the engine the scheduler PLACED the
           request on), so a 1900 s read timeout — which returns no response and therefore no
           ``x-km-endpoint`` — still has a KNOWN engine. Bucketing that long hold as "unknown" would
           move slot-seconds out of exactly the engine that was saturated.
        2. else the ``x-km-endpoint`` response header.
        3. else ``unknown`` — the dark-client / no-header case only.

        An OBSERVE-MODE or EXEMPT grant carries the ALIAS in ``endpoint`` (the whole retrieval
        phase runs in observe), so it is keyed by the response header when there is one and
        otherwise recorded under ``alias:<name>``: an alias must never be counted as an engine.

        ``busy_ms`` runs from the GRANT to the end of the forward, never from ``started`` — see
        :meth:`_record_attempt`, which computes all three durations from ONE end clock (XBATCH 6A)
        and hands the same numbers to the ledger booking.
        """
        try:
            header_engine = None
            if resp is not None:
                header_engine = resp.headers.get("x-km-endpoint") or None
            if ticket is not None and ticket.holds_slot and not ticket.exempt:
                engine = ticket.endpoint
            elif header_engine:
                engine = header_engine
            elif ticket is not None and ticket.endpoint:
                engine = f"{ALIAS_PREFIX}{ticket.endpoint}"
            else:
                engine = UNKNOWN_ENGINE

            model_id = None
            if resp is not None:
                model_id = resp.headers.get("x-litellm-model-id") or None

            self.job_usage.note_attempt(
                model=model,
                outcome=outcome,
                latency_ms=latency_ms,
                busy_ms=busy_ms,
                wait_ms=wait_ms,
                engine=engine,
                # XBATCH 6B: the per-job aggregate keys by unit CLASS (an extract request unit is
                # unique per request; ``by_unit`` must stay small). The ledger keeps the full unit.
                unit=gateway_ledger.unit_class(gateway_ledger._unit.get()),
                final=final,
                attempt=attempt,
                model_id=model_id,
            )
        except Exception as exc:  # noqa: BLE001 — telemetry must never break a model call
            logger.warning("timeline: usage note failed (swallowed): %s", exc)

    @staticmethod
    def _book_attempt(
        *,
        model: str,
        route: str,
        outcome: str,
        attempt: int,
        attempts_total: int,
        final: bool,
        latency_ms: float,
        busy_ms: float | None,
        wait_ms: float | None,
        status: int | None,
        ttfb_ms: float | None,
        ttft_ms: float | None,
        error: str | None,
        req_bytes: int | None,
        resp_bytes: int | None,
        upstream: dict[str, str] | None,
        stream: bool,
        finish_reason: str | None = None,
        stop_reason: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        engine: str | None = None,
        max_tokens: int | None = None,
        deadline_kind: str | None = None,
        deadline_timeout_s: float | None = None,
        deadline_rate_tps: float | None = None,
        deadline_rate_n: float | None = None,
        deadline_source: str | None = None,
        deadline_ceiling_bound: bool | None = None,
        cut_screen: str | None = None,
        cut_screen_run_tokens: int | None = None,
        content_chars: int | None = None,
        loop_period_chars: int | None = None,
        loop_period_tokens: int | None = None,
        loop_repeats: int | None = None,
        loop_chars: int | None = None,
        reply_parse: str | None = None,
        capture_id: str | None = None,
        backoff_ms: float | None = None,
    ) -> None:
        """The ledger write itself, split out only so the context manager above stays readable."""
        gateway_ledger.record_attempt(
            cut_screen=cut_screen,
            cut_screen_run_tokens=cut_screen_run_tokens,
            content_chars=content_chars,
            loop_period_chars=loop_period_chars,
            loop_period_tokens=loop_period_tokens,
            loop_repeats=loop_repeats,
            loop_chars=loop_chars,
            reply_parse=reply_parse,
            capture_id=capture_id,
            backoff_ms=backoff_ms,
            engine=engine,
            max_tokens=max_tokens,
            deadline_kind=deadline_kind,
            deadline_timeout_s=deadline_timeout_s,
            deadline_rate_tps=deadline_rate_tps,
            deadline_rate_n=deadline_rate_n,
            deadline_source=deadline_source,
            deadline_ceiling_bound=deadline_ceiling_bound,
            model=model,
            route=route,
            outcome=outcome,
            attempt=attempt,
            attempts_total=attempts_total,
            final=final,
            latency_ms=latency_ms,
            finish_reason=finish_reason,
            stop_reason=stop_reason,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            busy_ms=busy_ms,
            wait_ms=wait_ms,
            status=status,
            ttfb_ms=ttfb_ms,
            ttft_ms=ttft_ms,
            error=error,
            req_bytes=req_bytes,
            resp_bytes=resp_bytes,
            upstream=upstream,
            stream=stream,
        )

    def _post(
        self,
        url: str,
        body: dict,
        *,
        read_timeout_s: float | None = None,
        alias: str | None = None,
        retry_429: bool = True,
    ) -> httpx.Response:
        """POST with ×3 attempts, exponential backoff on 429/5xx/timeouts.

        ``alias`` and ``retry_429`` (session 142 lane d3-plumb) exist for :meth:`decide` alone; every other caller
        leaves them at their defaults and is byte-identical to before (bodies pinned by
        ``tests/unit/common/test_llm_wire_bodies_pin.py``). ``alias`` is the STABLE NAME a call is admitted and
        booked under when the body's ``model`` is not it — the d3 path route carries the engine's own model name
        in the body, which is no dispatcher engine and no ledger key. The BODY is never touched by it.
        ``retry_429=False`` makes a 429 final on its first attempt: no transient re-send and, under the
        dispatcher, no 429 wait ladder (a 4xx of that route is never sent again).

        Non-retryable HTTP errors (4xx other than 429) raise httpx.HTTPStatusError
        immediately; retryable failures raise after the final attempt.
        ``read_timeout_s`` overrides the default read timeout: DEFAULT_TIMEOUT's 300 s on a
        non-generating route, the alias's gateway timeout + 100 s on a generating one (R-136-32,
        :meth:`generating_default_read_s`).

        OI-179: every attempt — including the ones this loop silently absorbs — writes one
        record to the gateway ledger. The retries here are precisely what made the run
        scorecard's timeout/499 census unanswerable: with ``max_attempts = 1`` at the job level
        a transient 429/5xx/ReadTimeout that a retry papers over leaves NO trace anywhere.

        OI-102 incident fix: in DISPATCHED mode a 429 no longer spends one of those three
        attempts. It releases the ticket, waits the dispatch ladder and re-acquires, bounded in
        total by ``hold_s``; see the comment on the loop. Dark clients are unchanged.
        """
        self.require_ready()
        headers = {"Authorization": f"Bearer {self.api_key}"}
        # OI-1323 (a): a JOB-BOUND client rides the long transient ladder; every other caller keeps (1, 2).
        long_ladder = self._long_ladder()
        ladder: tuple[float, ...] = (
            self.transient.backoff_s if long_ladder else self.retry_backoff_s
        )
        attempts = len(ladder) + 1
        # OI-1323 (c2): ONE id per LOGICAL call, constant across its retries (and the 428 re-acquire), sent with the
        # attempt index on every dispatched forward so km-dispatch can see a failed call RECOVER. Dark clients send
        # neither (byte-identical).
        call_id = uuid.uuid4().hex if self.dispatch_url else None
        #: the slept pause before the current attempt (the ledger's ``backoff_ms``); None on attempt 0.
        backoff_ms: float | None = None
        model = alias if alias is not None else str(body.get("model") or "")
        route = self._ledger_route(url)
        # OI-1323 (b): a journaled job's chat call takes its key at ISSUE (once per logical call; retries reuse it)
        # and, when the claim loaded an answer for it, REPLAYS that raw 2xx body: no ticket, no engine call.
        journal = (
            self.journal
            if self.journal is not None and route in JOURNAL_ROUTES and job_bound(self.dispatch_ctx)
            else None
        )
        jkey = journal.begin(route, body) if journal is not None else None
        if journal is not None and jkey is not None:
            hit = journal.lookup(jkey)
            if hit is not None:
                return self._replay(hit, url=url, model=model, route=route)
        # R-136-32: a GENERATING route with no caller value waits the alias's gateway timeout + 100
        # (fallback 1900), never DEFAULT_TIMEOUT's 300. Non-generating routes keep the client default.
        default_read_s: float | None = None
        default_anchored = False
        if read_timeout_s is None and _is_generating_route(route):
            default_read_s, default_anchored = self.generating_default(model)
        effective_read_s = read_timeout_s if read_timeout_s is not None else default_read_s
        timeout = (
            httpx.Timeout(connect=10.0, read=effective_read_s, write=30.0, pool=10.0)
            if effective_read_s is not None
            else httpx.USE_CLIENT_DEFAULT
        )
        # Plan TIMEOUT row 2b: a generating route with an integer budget gets a per-attempt
        # Limits (budget + the placed engine's full-load rate off the grant). The BODY is never
        # changed; with the lever off (or no rate) the attempt's timeout object is exactly
        # today's. Embeddings / rerank carry no max_tokens and derive nothing.
        raw_budget = body.get("max_tokens")
        budget: int | None = (
            raw_budget
            if isinstance(raw_budget, int)
            and not isinstance(raw_budget, bool)
            and _is_generating_route(route)
            else None
        )
        fixed_read_s = (
            float(effective_read_s)
            if effective_read_s is not None
            else float(DEFAULT_TIMEOUT.read or 0)
        )
        # OI-102 incident (measured 2026-08-24): a LiteLLM deployment cooldown answered 336 x
        # 429 inside four seconds, and the transient ladder above (1 s, 2 s, raise) burned all
        # three attempts inside that burst — jobs FAILED permanently against an engine that was
        # merely cooling. Under the dispatcher a gateway 429 means "the engine is saturated",
        # which is precisely what the queue exists to absorb: hand the ticket back, wait the
        # DISPATCH ladder (3, 10, 30 s, last value repeating), and re-acquire — the dispatcher
        # holds the waiter until capacity frees, so the queue does the pacing. These waits are
        # counted separately from ``i`` so a 429 storm cannot consume the transient budget
        # (counting them would make the fix cosmetic), and their total is bounded by ``hold_s``
        # — the same bound acquire() applies when every candidate engine is down. DARK CLIENTS
        # (no dispatch_url, hence no ticket) never enter this path and stay byte-identical.
        n429 = 0
        wait_429_s = 0.0
        i = 0
        while i < attempts:
            # Plan TIMEOUT row 3a (IT-4 rows 1-2; OCR-7, TOOLS-8): a lease heartbeat BEFORE EVERY
            # ATTEMPT, so the longest un-beaten window is ONE attempt, never a whole x3 chain or
            # a hybrid page's three sequential chains (9069 s > the 7200 s reaper). Owner thread
            # only (DispatchContext.beat self-guards, H3) and throttled by make_heartbeat.
            # Taken BEFORE `started`, so a beat's DB write never lands in latency_ms.
            self._beat_owner()
            last = i == attempts - 1
            started = time.monotonic()
            # OI-102: one ticket per ATTEMPT, never reused. The dispatcher frees the slot as
            # soon as the forward finishes (any outcome), so a retry must ask again — and the
            # ``finally`` below only forgets the ticket, it does not release it.
            #
            # OI-392: ``granted`` is taken IMMEDIATELY AFTER the grant. `started` is before it,
            # so latency_ms spans (queue wait + forward) while the SLOT is held only for the
            # forward. An _acquire_slot that RAISES records no ledger attempt at all, so it is
            # counted here instead — it is the stated exclusion from the busy/wait/latency
            # identity, and it makes the row incomplete.
            try:
                ticket = self._acquire_slot(model)
            except Exception:
                self.job_usage.note_acquire_failed()
                raise
            granted = time.monotonic()
            limits = (
                self._limits(budget, ticket, fixed_read_s, model) if budget is not None else None
            )
            try:
                try:
                    resp = self._client.post(
                        url,
                        json=body,
                        headers=self._declared_headers(
                            self._deadline_headers(
                                self._call_headers(
                                    self._km_call_headers(headers, call_id, i), ticket
                                ),
                                limits,
                            ),
                            ticket,
                            self._attempt_timeout(timeout, limits),
                            limits,
                        ),
                        timeout=self._attempt_timeout(timeout, limits),
                    )
                    if resp.status_code == 428 and ticket is not None:
                        # 428 = "ticket required or expired". This is NOT only an edge case:
                        # the dispatcher releases the slot BEFORE answering a failed forward,
                        # so the silent >=500 retry just below can re-present a ticket the
                        # dispatcher has already forgotten. Re-acquire ONCE; a second 428 is a
                        # real contract fault and raises through raise_for_status.
                        self._record_attempt(
                            model=model,
                            route=route,
                            outcome=gateway_ledger.classify_status(resp.status_code),
                            attempt=i,
                            attempts_total=attempts,
                            final=False,
                            started=started,
                            status=resp.status_code,
                            resp=resp,
                            granted=granted,
                            ticket=ticket,
                            limits=limits,
                            backoff_ms=backoff_ms,
                        )
                        self._inflight.remove(ticket)
                        try:
                            ticket = self._acquire_slot(model)
                        except Exception:
                            self.job_usage.note_acquire_failed()
                            raise
                        started = time.monotonic()
                        granted = time.monotonic()
                        # A new grant may be a different engine at a different rate.
                        limits = (
                            self._limits(budget, ticket, fixed_read_s, model)
                            if budget is not None
                            else None
                        )
                        resp = self._client.post(
                            url,
                            json=body,
                            headers=self._declared_headers(
                                self._deadline_headers(
                                    self._call_headers(
                                        self._km_call_headers(headers, call_id, i), ticket
                                    ),
                                    limits,
                                ),
                                ticket,
                                self._attempt_timeout(timeout, limits),
                                limits,
                            ),
                            timeout=self._attempt_timeout(timeout, limits),
                        )
                except httpx.TransportError as exc:  # timeouts, connect/read failures
                    # Plan TIMEOUT row 2c: a ReadTimeout under a DERIVED deadline is NOT re-sent —
                    # the same body would expire again at the same derived T (R-122-21: a timeout
                    # is the engine's or the value's fault, never something a re-send fixes). The
                    # CAUGHT instance is re-raised: no new class, so every name- or isinstance-
                    # based reader (the orchestrator's reason_code stamp included) sees today's
                    # "ReadTimeout". Fixed deadlines and every other transport class keep x3.
                    derived_expiry = (
                        isinstance(exc, httpx.ReadTimeout)
                        and limits is not None
                        and limits.kind == "derived"
                    )
                    # A ReadTimeout at the gateway-ANCHORED default is not re-sent either — the
                    # gateway should have answered (408) 100 s earlier, so the request or the gateway
                    # is hung and the same body would hang again. CONTROLLER decision under R-122-21 /
                    # R-136-32's "a client timeout only catches hangs" (lane GENTIMEOUT r1 SCOPE-1), not
                    # an owner ruling; reversible by deleting this rule and its stream twin. ANCHORED
                    # means the value came from a READ gateway timeout (r1 MINOR-1): the 1900 fallback
                    # can sit BELOW an alias's gateway (km-extract-1 at 3700), so a fallback-valued
                    # ReadTimeout keeps the x3 ladder, as do connect / protocol errors and an explicit
                    # caller value.
                    anchored_expiry = (
                        isinstance(exc, httpx.ReadTimeout)
                        and default_anchored
                        and not derived_expiry
                    )
                    # OI-1323 (a2 / m5): a failure after >= late_s of ENGINE time (grant -> now) may have paid a
                    # generation, so that call keeps today's bound of at most LATE_MAX_RESENDS re-sends in total.
                    late_final = self._late_final(long_ladder, i, granted)
                    self._record_attempt(
                        model=model,
                        route=route,
                        outcome=gateway_ledger.classify_exception(exc),
                        attempt=i,
                        attempts_total=attempts,
                        final=last or derived_expiry or anchored_expiry or late_final,
                        started=started,
                        error=gateway_ledger.error_name(exc),
                        granted=granted,
                        ticket=ticket,
                        limits=limits,
                        backoff_ms=backoff_ms,
                    )
                    if derived_expiry:
                        self._tag_deadline(exc, limits, ticket, model, route, derived=True)
                        raise
                    if last or anchored_expiry or late_final:
                        self._tag_deadline(exc, limits, ticket, model, route)
                        raise
                    backoff_ms = self._retry_pause(i, ladder, long_ladder, ticket)
                    if long_ladder:
                        ticket = (
                            None  # _retry_pause forgot it before the wait (the forward is over)
                        )
                    i += 1
                    continue
                self._note_endpoint(resp)
                if resp.status_code == 429 and ticket is not None and retry_429:
                    delay, spent = self._plan_429_wait(n429, wait_429_s)
                    self._record_attempt(
                        model=model,
                        route=route,
                        outcome=gateway_ledger.classify_status(resp.status_code),
                        attempt=i,
                        attempts_total=attempts,
                        final=spent,
                        started=started,
                        status=resp.status_code,
                        resp=resp,
                        granted=granted,
                        ticket=ticket,
                        limits=limits,
                        backoff_ms=backoff_ms,
                    )
                    if spent:
                        self._raise_for_status(resp, limits, ticket, model, route)
                    n429 += 1
                    wait_429_s += delay
                    # Give the slot back BEFORE sleeping: holding a ticket through a 30 s wait
                    # would starve the very queue we are waiting on. ``_acquire_slot`` at the
                    # top of the loop re-checks ``_aborted``, so an abort landing during the
                    # sleep raises ClientAborted instead of re-entering the dispatcher.
                    self._yield_slot(ticket)
                    ticket = None
                    self._wait_429(delay)
                    continue  # deliberately WITHOUT ``i += 1`` — a 429 is not an attempt
                retryable = (
                    ((resp.status_code == 429 and retry_429) or resp.status_code >= 500)
                    and not last
                    and not (resp.status_code >= 500 and self._late_final(long_ladder, i, granted))
                )
                self._record_attempt(
                    model=model,
                    route=route,
                    outcome=gateway_ledger.classify_status(resp.status_code),
                    attempt=i,
                    attempts_total=attempts,
                    final=not retryable,
                    started=started,
                    status=resp.status_code,
                    resp=resp,
                    granted=granted,
                    ticket=ticket,
                    limits=limits,
                    backoff_ms=backoff_ms,
                )
                if retryable:
                    backoff_ms = self._retry_pause(i, ladder, long_ladder, ticket)
                    if long_ladder:
                        ticket = (
                            None  # _retry_pause forgot it before the wait (the forward is over)
                        )
                    i += 1
                    continue
                self._raise_for_status(resp, limits, ticket, model, route)
                if journal is not None and jkey is not None:
                    journal.keep(
                        jkey,
                        route,
                        resp.status_code,
                        resp.content,
                        resp.headers.get("x-km-endpoint"),
                        _usage_tokens(resp),
                    )
                return resp
            finally:
                if ticket is not None:
                    self._inflight.remove(ticket)
        raise AssertionError("unreachable")  # pragma: no cover

    # --------------------------------------------------------------- the call journal (OI-1323 (b))

    def _replay(self, hit: Stored, *, url: str, model: str, route: str) -> httpx.Response:
        """A journaled answer as the response of THIS call: the stored raw 2xx bytes (and the engine that answered),
        no ticket taken, no engine call. The ledger books ONE row with outcome ``replayed`` carrying the ORIGINAL's
        tokens (saved work, never engine output); the per-job accumulator counts it apart (``by_outcome``), so no
        token or call sum and no dispatcher rate book ever sees it. Never raises on telemetry."""
        headers = {"content-type": "application/json"}
        if hit.endpoint:
            headers["x-km-endpoint"] = hit.endpoint
        resp = httpx.Response(
            hit.status, content=hit.response, headers=headers, request=httpx.Request("POST", url)
        )
        self._note_endpoint(resp)
        self._beat_owner()  # review r1 m7 (c): a long serial replay keeps the lease (owner thread only, throttled)
        try:
            # OI-1168's re-send link: a replayed FIRST send counts as attempt 0, so a re-send of an empty-'length'
            # answer books its rows after it (the link reads the first send's last attempt at begin_resend).
            link = _RESEND_LINK.get()
            if link is not None and not link.resending:
                link.last_attempt = 0
            self.job_usage.note_replayed()
            ctx = self.dispatch_ctx
            outer = gateway_ledger._purpose.get()
            with (
                gateway_ledger.request_context(
                    doc_id=ctx.doc_id if ctx is not None else None,
                    job_id=ctx.job_id if ctx is not None else None,
                ),
                gateway_ledger.validated_purpose(self._purpose)
                if outer is None and self._purpose
                else contextlib.nullcontext(),
            ):
                gateway_ledger.record_attempt(
                    model=model,
                    route=route,
                    outcome=REPLAYED,
                    attempt=0,
                    attempts_total=0,
                    final=True,
                    latency_ms=0.0,
                    status=hit.status,
                    resp_bytes=len(hit.response),
                    upstream={"x-km-endpoint": hit.endpoint} if hit.endpoint else None,
                    prompt_tokens=hit.usage.get("prompt_tokens"),
                    completion_tokens=hit.usage.get("completion_tokens"),
                )
        except Exception as exc:  # noqa: BLE001 — telemetry must never break a model call
            logger.warning("gateway ledger: replay record failed (swallowed): %s", exc)
        return resp

    # --------------------------------------------------------------- the transient ladder (OI-1323 (a))

    def _long_ladder(self) -> bool:
        """True when THIS call rides ``[llm.transient_retry]``: the lever is on, the client is bound to a claimed job
        (``job_bound`` — the predicate the admission holds and the 429 wait use), and ``retry_backoff_s`` allows a
        retry at all (a probe's or ``keyword_llm``'s ``()`` stays one attempt)."""
        return bool(
            self.transient.enabled and self.retry_backoff_s and job_bound(self.dispatch_ctx)
        )

    def _late_final(self, long_ladder: bool, i: int, granted: float) -> bool:
        """Design a2 / m5: on the long ladder a failure that came after ``late_s`` of engine time is final once the
        call has already been re-sent LATE_MAX_RESENDS times (today's bound); the short ladder never exceeds it."""
        return bool(
            long_ladder
            and i >= LATE_MAX_RESENDS
            and (time.monotonic() - granted) >= self.transient.late_s
        )

    def _km_call_headers(
        self, headers: dict[str, str], call_id: str | None, attempt: int
    ) -> dict[str, str]:
        """OI-1323 (c2): ``X-KM-Call`` (one id per logical call) and ``X-KM-Attempt`` (0-based) on a DISPATCHED
        forward; a dark call (no call id) is byte-identical."""
        if call_id is None:
            return headers
        return {**headers, CALL_ID_HEADER: call_id, CALL_ATTEMPT_HEADER: str(int(attempt))}

    def _retry_pause(
        self, i: int, ladder: tuple[float, ...], long_ladder: bool, ticket: Ticket | None
    ) -> float:
        """The pause before attempt ``i + 1``; returns it in ms (the next row's ``backoff_ms``).

        The short ladder is today's plain ``time.sleep`` byte-for-byte. The long one first FORGETS the ticket (the
        dispatcher freed the slot when the forward ended, so nothing is in flight while the call waits and the
        in-flight count / stop machinery never see a 60 s forward), draws its jittered step and waits it out
        interruptibly (:meth:`_transient_wait`)."""
        if not long_ladder:
            time.sleep(ladder[i])
            return float(ladder[i]) * 1000.0
        if ticket is not None:
            self._inflight.remove(ticket)
        delay = self.transient.draw(i, self.transient_rng)
        self._transient_wait(delay)
        return delay * 1000.0

    def _transient_wait(self, delay: float) -> None:
        """Sleep out one long-ladder pause like :meth:`_wait_429` (design a3): the lease is beaten on both sides
        (a no-op off the owner thread, H3; a fan-out stage's ``run_fanout`` on_tick keeps the lease meanwhile), the
        wait is registered HOLDING and sleeps on the worker-stop abort (a stop takes the FREE path at once,
        ``WorkerStopping``), and an ``abort_inflight`` landing during it ends it within one poll
        (:class:`ClientAborted` — the job is being torn down; free like the abort that caused it)."""
        self._beat_owner()
        if self.transient_sleep is not None:
            self.transient_sleep(delay)
        elif delay > 0:
            with _stop.holding("transient wait"):
                end = time.monotonic() + delay
                while not self._aborted:
                    left = end - time.monotonic()
                    if left <= 0:
                        break
                    _stop.hold_wait(min(left, TRANSIENT_POLL_S), "transient wait")
        if self._aborted:
            raise ClientAborted(
                "this LLMClient was aborted during a transient-retry wait (its job lost its fence or failed)"
            )
        self._beat_owner()

    # --------------------------------------------------------------- deadlines (plan TIMEOUT)

    def _observe_applies(self, ticket: Ticket | None, model: str) -> bool:
        """OI-750: an OBSERVE-mode grant (ticket present, holds no slot) on an alias ``[llm.deadline_observe]``
        lists, with that table on. Admit-mode grants and dark clients never qualify."""
        observe = getattr(self, "observe_params", None)
        return (
            ticket is not None
            and not ticket.holds_slot
            and observe is not None
            and observe.applies(model)
        )

    def _limits(
        self, budget: int, ticket: Ticket | None, fixed_read_s: float, model: str = ""
    ) -> Limits:
        """One attempt's Limits: the caller's budget + the placed engine's grant rate.

        A dark client (no ticket) and an older-dispatcher grant (no rate) read cold — today's fixed
        timeout. An OBSERVE-mode grant (retrieval phase) carries no rate either; for an alias
        ``[llm.deadline_observe]`` lists, the rate is this process's live book, else the measured
        seed (OI-750), and with neither the fixed value stands AND a timeout-configuration alert is
        raised. ``deadline_override`` is the rehearsal's test hook and wins over both.
        """
        rate = ticket.rate if ticket is not None else None
        params = self.deadline_params
        observe = self._observe_applies(ticket, model) and rate is None
        # r1 MINOR-3: a DARK client (no dispatcher configured) on a listed alias with the table on gets no rate
        # (it never consults the book or seed — no phase is known without a grant), but it is not SILENT: the
        # fixed value stands and the same no-rate alert is raised.
        observe_params = getattr(self, "observe_params", None)
        dark = (
            ticket is None
            and not self.dispatch_url
            and observe_params is not None
            and observe_params.applies(model)
        )
        gateway_source = "not_read"
        seed_ignored: str | None = None
        if observe:
            timeouts, routes = self._gateway_info()
            # r1 MAJOR-1: the observe alias's OWN gateway timeout (km-generate is served at 1800 s; the
            # [extraction].gateway_timeout_s mirror, 3700, is the INGESTION aliases' value, R-124-3). The mirror is
            # only the FALLBACK when /model/info cannot be read for the alias, and the alert says which was used.
            alias_gw = timeouts.get(model)
            gateway_source = "model_info" if alias_gw is not None else "mirror_fallback"
            rate, seed_ignored = observe_rate(model, params, self.observe_params, routes.get(model))
            # this path's own short-budget threshold and gateway reference; the [llm.deadline] values (the extract
            # band-aid, the mirror) are untouched for every admit-mode grant
            params = replace(
                _observe_book_params(params, self.observe_params),
                gateway_s=alias_gw if alias_gw is not None else params.gateway_s,
            )
        if self.deadline_override is not None:
            rate, params = self.deadline_override.apply(rate, params)
        limits = derive_limits(budget, rate, fixed_timeout_s=fixed_read_s, cfg=params)
        if observe or dark:
            self._observe_alert(
                model,
                limits,
                fixed_read_s,
                params,
                gateway_source=gateway_source,
                seed_ignored=seed_ignored,
                dark_client=dark,
            )
        return limits

    def generating_default(self, model: str) -> tuple[float, bool]:
        """R-136-32: ``(read timeout, anchored)`` for a GENERATING call on ``model`` whose caller passes none —
        the alias's own gateway timeout (``/model/info``, cached per gateway for :data:`MODEL_INFO_TTL_S`, the
        last good reading kept across a failed refresh) + :data:`GENERATING_DEFAULT_MARGIN_S` with
        ``anchored`` True, else :data:`GENERATING_DEFAULT_FALLBACK_S` with ``anchored`` False (no reading of
        that alias's timeout exists in this process). Never raises."""
        gw = self._gateway_info()[0].get(model)
        if gw is None or gw <= 0:
            return GENERATING_DEFAULT_FALLBACK_S, False
        return float(gw) + GENERATING_DEFAULT_MARGIN_S, True

    def generating_default_read_s(self, model: str) -> float:
        """The read-timeout half of :meth:`generating_default`."""
        return self.generating_default(model)[0]

    def _gateway_info(self) -> tuple[dict[str, float], dict[str, str]]:
        """r1 MAJOR-1 / MINOR-4: ``({alias: gateway timeout_s}, {alias: "<served_name>@<api_base>"})`` from ONE
        read of the gateway's ``/model/info`` (metadata only, THROUGH the gateway — no engine host is contacted,
        R-118-26), cached per gateway for :data:`MODEL_INFO_TTL_S`. Parsed by the shared readers
        (``alias_timeouts_from_model_info``; the OI-657 route table), so an alias with conflicting rows reads as
        absent = unreadable. Never raises. Lane GENTIMEOUT r1 MINOR-1, STALE-WHILE-ERROR: a failed refresh (an
        exception or a non-200) KEEPS the last good reading for this gateway (re-stamped, so the next refresh is
        one TTL later); only a process that never read the gateway gets ``({}, {})`` (the caller falls back)."""
        from km.common import serving

        base = (self.base_url or "").rstrip("/")
        now = time.monotonic()
        with _OBSERVE_LOCK:
            hit = _GATEWAY_INFO.get(base)
        if hit is not None and now - hit[0] < MODEL_INFO_TTL_S:
            return hit[1], hit[2]
        timeouts: dict[str, float] = {}
        routes: dict[str, str] = {}
        ok = False
        try:
            if base:
                root = base[: -len("/v1")] if base.endswith("/v1") else base
                resp = self._client.get(
                    root + serving.MODEL_INFO_PATH,
                    headers={"Authorization": f"Bearer {self.api_key}"} if self.api_key else {},
                    timeout=MODEL_INFO_READ_S,
                )
                if resp.status_code == 200:
                    body = resp.json()
                    timeouts = serving.alias_timeouts_from_model_info(body)
                    routes = {
                        alias: f"{r.served_name}@{r.api_base}"
                        for alias, r in serving._routes_from_model_info(body).items()
                    }
                    ok = True
                else:
                    logger.warning(
                        "gateway /model/info read failed (per-alias timeouts): HTTP %s",
                        resp.status_code,
                    )
        except Exception as exc:  # noqa: BLE001 — an unreadable gateway is a reported state
            logger.warning("gateway /model/info read failed (per-alias timeouts): %s", exc)
            timeouts, routes = {}, {}
        with _OBSERVE_LOCK:
            if not ok and hit is not None and (hit[1] or hit[2]):
                timeouts, routes = hit[1], hit[2]  # stale-while-error: keep the last good reading
            _GATEWAY_INFO[base] = (now, timeouts, routes)
        return timeouts, routes

    def _observe_alert(
        self,
        model: str,
        limits: Limits,
        fixed_read_s: float,
        params: DeadlineParams,
        *,
        gateway_source: str = "not_read",
        seed_ignored: str | None = None,
        dark_client: bool = False,
    ) -> None:
        """OI-750 / R-122-29: an observe-mode (or dark-client) attempt that found NO rate (fixed / cold), or whose
        derived T exceeds the alias's gateway timeout (ceiling_bound), raises the timeout-configuration alert:
        one throttled ``llm.timeout_config`` degradation row (warn / fail) and a throttled log WARNING. The call
        itself goes as it is, with its full budget, at read timeout min(T, gateway + 100). Never raises."""
        try:
            if limits.kind == "fixed" and limits.source == "cold":
                severity, suspect = "warn", "no_rate_known"
            elif limits.ceiling_bound:
                severity, suspect = "fail", "gateway_timeout_below_budget_at_rate"
            else:
                return
            detail = {
                "suspect": suspect,
                "model": model,
                "budget": limits.max_tokens,
                "fixed_timeout_s": float(fixed_read_s),
                "read_timeout_s": round(float(limits.read_timeout_s), 3),
                "derived_t_s": limits.ceiling_t_s,
                "rate_tps": limits.rate_tps,
                "rate_source": limits.source,
                "gateway_s": params.gateway_s,
                "gateway_source": gateway_source,
                "seed_ignored": seed_ignored,
                "dark_client": dark_client,
                "fix": "[llm.deadline_observe] seed_rate_tps (measured) or the gateway timeout (owner)",
            }
            record_degradation(
                TIMEOUT_CONFIG_CLASS,
                severity=severity,
                subject_type="endpoint",
                subject_id=model,
                detail=detail,
            )
            now = time.monotonic()
            key = (model, suspect)
            with _OBSERVE_LOCK:
                last = _OBSERVE_ALERT_LOGGED.get(key)
                due = last is None or now - last >= OBSERVE_ALERT_LOG_INTERVAL_S
                if due:
                    _OBSERVE_ALERT_LOGGED[key] = now
            if due:
                logger.warning("timeout configuration (%s): %s", TIMEOUT_CONFIG_CLASS, detail)
        except Exception as exc:  # noqa: BLE001 — an alert never fails the call it describes
            logger.warning("observe deadline alert failed (swallowed): %s", exc)

    @staticmethod
    def _deadline_headers(headers: dict[str, str], limits: Limits | None) -> dict[str, str]:
        """Plan TIMEOUT row 4e (R-122-29): a CEILING-BOUND attempt (derived T > the gateway
        mirror) carries ``X-KM-Deadline-Ceiling-T-S`` = the UN-ceilinged T, so km-dispatch (plan
        outage's writer) can raise the timeout-configuration alert BEFORE the forward. The
        dispatcher forwards only authorization / content-type upstream, so the header stops there.
        The call itself goes with its full budget; this module RAISES NOTHING."""
        if limits is None or not limits.ceiling_bound or limits.ceiling_t_s is None:
            return headers
        return {**headers, CEILING_T_HEADER: f"{limits.ceiling_t_s:.3f}"}

    def _declared_headers(
        self,
        headers: dict[str, str],
        ticket: Ticket | None,
        timeout: Any,
        limits: Limits | None,
    ) -> dict[str, str]:
        """Plan OUTAGE Row 3 (b): every DISPATCHED forward declares its effective per-attempt read timeout
        (``X-KM-Read-Timeout-S``) and its kind (``X-KM-Deadline-Kind``: ``derived`` | ``fixed``), so km-dispatch can
        tell a CLIENT TIMEOUT (a 499 at the declared deadline) from a plain disconnect. The value is the one set on
        THIS httpx request — the derived T, the caller's override, or (``USE_CLIENT_DEFAULT``) the client's own
        timeout object's read value — never a literal. A dark client (no ticket) sends nothing new."""
        if ticket is None:
            return headers
        try:
            read = timeout.read if isinstance(timeout, httpx.Timeout) else self._client.timeout.read
        except Exception:  # noqa: BLE001 — a declaration never fails the call
            read = None
        if read is None:
            return headers
        kind = limits.kind if limits is not None else "fixed"
        return {
            **headers,
            READ_TIMEOUT_HEADER: f"{float(read):.3f}",
            DEADLINE_KIND_HEADER: "derived" if kind == "derived" else "fixed",
        }

    @staticmethod
    def _attempt_timeout(timeout: Any, limits: Limits | None) -> Any:
        """The attempt's httpx timeout: today's object unless the deadline was DERIVED."""
        if limits is None or limits.kind != "derived":
            return timeout
        return httpx.Timeout(connect=10.0, read=limits.read_timeout_s, write=30.0, pool=10.0)

    def _tag_deadline(
        self,
        exc: BaseException,
        limits: Limits | None,
        ticket: Ticket | None,
        model: str,
        route: str,
        *,
        derived: bool = False,
    ) -> None:
        """Plan TIMEOUT rows 2c / 4a / 4b: ATTRIBUTES on the instance ``_post`` already raises —
        ``.km_deadline`` (the attempt's Limits as a plain dict) and, on a derived expiry,
        ``.km_derived = True``. The exception CLASS never changes. Never raises."""
        if limits is None:
            return
        try:
            engine = ticket.endpoint if ticket is not None and ticket.holds_slot else None
            deadline = limits.as_deadline(
                engine=engine, model=model, route=route, gateway_s=self.deadline_params.gateway_s
            )
            setattr(exc, "km_deadline", deadline)  # noqa: B010 — an attribute, never a new class
            if derived:
                setattr(exc, "km_derived", True)  # noqa: B010
        except Exception as tag_exc:  # noqa: BLE001 — attribution must never mask the failure
            logger.warning("deadline: tagging the exception failed (swallowed): %s", tag_exc)

    def _raise_for_status(
        self,
        resp: httpx.Response,
        limits: Limits | None,
        ticket: Ticket | None,
        model: str,
        route: str,
    ) -> None:
        """``resp.raise_for_status()``, tagging the HTTPStatusError (a 408 included) first.

        OI-1340 (REVIEW-OPUS-r2 n2): a 499 that answers a call THIS client cancelled (``abort_inflight``
        had run: the dispatcher ended the forward on our /release or disconnect) is marked
        ``km_own_cancel`` — the only 499 ``km.orchestrator.outage`` re-queues free. Any other 499 (an
        upstream passing one through) stays charged, so free re-queues cannot loop on it."""
        try:
            resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            self._tag_deadline(exc, limits, ticket, model, route)
            if resp.status_code == 499 and self._aborted:
                setattr(exc, "km_own_cancel", True)  # noqa: B010 — an attribute httpx does not declare
            raise

    # --------------------------------------------------------------- dispatch

    def _dispatch_429_delay(self, n: int) -> float:
        """The n-th 429 wait off the dispatch ladder; the LAST value repeats forever.

        Deliberately the DISPATCH ladder (``[dispatch].retry_backoff_s``, default 3/10/30 s),
        not ``retry_backoff_s``: a saturated engine needs a real pause, and 1 s / 2 s is what
        the incident proved useless.
        """
        ladder = self._dispatch.backoff_s
        if not ladder:
            return 0.0
        return max(0.0, ladder[min(n, len(ladder) - 1)])

    def _plan_429_wait(self, n429: int, wait_429_s: float) -> tuple[float, bool]:
        """(delay for the n-th ticketed 429, whether that wait would exhaust the budget).

        Shared by ``_post`` and ``_stream_chat`` (OI-243) so the two paths cannot drift: the
        bound is ``hold_s`` on the cumulative wait, with ``_MAX_429_WAITS`` as the
        termination stop for an all-zero ladder.
        """
        delay = self._dispatch_429_delay(n429)
        spent = wait_429_s + delay > self._dispatch.hold_s or n429 >= _MAX_429_WAITS
        return delay, spent

    def _yield_slot(self, ticket: Ticket) -> None:
        """Stop presenting ``ticket`` and hand its slot back to the dispatcher (best effort)."""
        self._inflight.remove(ticket)
        self._release_ticket(ticket)

    def _wait_429(self, delay: float) -> None:
        """Sleep out one dispatch-ladder 429 wait, beating the owner lease on both sides.

        Plan OUTAGE Row 1 classes a 429 OUTAGE (the gateway cooling a failing engine), and this
        wait runs AFTER ``_yield_slot`` gave the ticket back (no forward in flight). So for a
        JOB-bound client (``job_bound``, the same predicate as the two admission holds) the wait is
        registered as HOLDING and sleeps on the worker-stop abort: a SIGTERM here takes the FREE
        path (``WorkerStopping`` -> the outage arm's free re-queue) instead of the ledger's
        flush-and-die and a charged reap (out-c branch review MINOR-2, FOLLOWUPS F29). An unbound
        caller (km-api, eval drivers) keeps the plain sleep byte-for-byte."""
        self._beat_owner()
        if delay > 0:
            if job_bound(self.dispatch_ctx):
                with _stop.holding("429 wait"):
                    _stop.hold_wait(delay, "429 wait")
            else:
                time.sleep(delay)
        self._beat_owner()

    def _release_ticket(self, ticket: Ticket) -> None:
        """Best-effort /release of a ticket we are about to stop presenting. Never raises."""
        if not self.dispatch_url:
            return
        release(self._client, self.dispatch_url, api_key=self.api_key or "", ticket=ticket)

    def _beat_owner(self) -> None:
        """Lease heartbeat before every attempt (plan TIMEOUT row 3a) and around a 429 wait — a
        no-op off the owner thread (H3).

        ``DispatchContext.beat`` self-guards on ``owner_thread`` and swallows, so a fan-out
        thread sleeping out a 429 never touches the DB and a failed beat never fails the call.
        """
        ctx = self.dispatch_ctx
        if ctx is not None:
            ctx.beat()

    def _acquire_slot(self, model: str) -> Ticket | None:
        """Block for a dispatcher slot; ``None`` when no dispatcher is configured (dark).

        Uses the client's own httpx.Client on purpose: same connection pool, same transport
        (tests hang one MockTransport off both the control plane and the forward routes).
        """
        if not self.dispatch_url:
            return None
        if self._aborted:
            # Checked AFTER the dark return so an aborted dark client stays byte-identical.
            raise ClientAborted(
                "this LLMClient was aborted (its job lost its fence or failed); "
                f"refusing to acquire a dispatcher slot for {model!r}"
            )
        ticket = acquire(
            self._client,
            self.dispatch_url,
            model=model,
            api_key=self.api_key or "",
            ctx=self.dispatch_ctx,
            poll_s=self._dispatch.poll_s,
            backoff_s=self._dispatch.backoff_s,
            hold_s=self._dispatch.hold_s,
        )
        if self._aborted:
            # The mid-poll window: this thread was already INSIDE acquire()'s long poll when
            # the abort fired, so the pre-check above is behind it and its wid held no ticket
            # for the drain to release. Hand the grant straight back (best effort; release()
            # never raises) rather than spend a slot on a job whose lease is gone. This also
            # settles the add-after-drain interleaving: the ticket never enters the registry.
            release(self._client, self.dispatch_url, api_key=self.api_key or "", ticket=ticket)
            raise ClientAborted(
                "this LLMClient was aborted while waiting for a dispatcher slot for "
                f"{model!r}; the granted slot was released"
            )
        self._inflight.add(ticket)
        return ticket

    @staticmethod
    def _call_headers(headers: dict[str, str], ticket: Ticket | None) -> dict[str, str]:
        if ticket is None:
            return headers
        return {**headers, "X-KM-Ticket": ticket.ticket}

    def _note_endpoint(self, resp: httpx.Response) -> None:
        """Record which engine the dispatcher actually chose (routing is server-side now).

        Dark clients never read the header at all: ``last_endpoint`` is a dispatcher fact, and
        a gateway that grew a same-named header must not be able to populate it.
        """
        if not self.dispatch_url:
            return
        endpoint = resp.headers.get("x-km-endpoint")
        if endpoint:
            self.last_endpoint = endpoint

    def inflight_count(self) -> int:
        """How many forwards are still presenting a ticket (OI-392).

        Non-zero at write time means ``run_fanout``'s ``shutdown(wait=False)`` left stragglers that
        may still be recording attempts AFTER the usage row is written, so the row is a LOWER BOUND
        and must be marked ``incomplete``.
        """
        try:
            # Read the registry's own map size rather than adding a method to
            # km.dispatch.client, which is not this lane's file (charter §6).
            return len(self._inflight._tickets)
        except Exception:  # noqa: BLE001 — a diagnostic must never break teardown
            return 0

    def abort_inflight(self) -> None:
        """Hand back every ticket still presented on an in-flight request. NEVER raises.

        The fence-loss path (task 8): the job's lease is gone, its threads are being torn down,
        and their forwards may block for the rest of a 1900 s read timeout. Releasing the
        tickets cancels those forwards dispatcher-side and returns the slots to live work
        immediately instead of at ticket expiry. OI-1340: ``run_job`` now calls it at EVERY job end
        (done included, before ``close()``) and a worker stop calls it for the running job; after the
        releases it shuts down the client's in-flight sockets (:meth:`_cut_inflight_connections`).

        It is also a GATE (task 11), because releasing in-flight tickets alone does not
        contain a fan-out straggler that has not POSTed yet: the client is marked aborted and
        every LATER ``_acquire_slot`` on it raises :class:`ClientAborted`, the 428 re-acquire
        path included. One-way and per-client — the client is per JOB, so nothing legitimate
        ever uses it again. DARK CLIENTS ARE UNTOUCHED: with no ``dispatch_url`` this returns
        before setting the flag, and the flag is read only after the same dark check.
        """
        if not self.dispatch_url:
            return
        self._aborted = True
        for ticket in self._inflight.drain():
            release(self._client, self.dispatch_url, api_key=self.api_key or "", ticket=ticket)
        self._cut_inflight_connections()

    def _cut_inflight_connections(self) -> int:
        """Shut down the socket of every connection of this client that is carrying a request (OI-1340).

        Releasing a ticket asks the dispatcher to end its forward; this is the second, independent cut.
        Closing an httpx client does NOT wake a thread blocked reading on one of its connections, and
        sends nothing to the peer until that read ends (measured: the read runs to its own timeout and
        then raises ReadError) — which is the session-147 stray call of link job 147880: a fan-out
        thread whose job had failed held its forward for its whole 3,800 s read timeout and ended in a
        ReadError. ``shutdown(SHUT_RDWR)`` wakes the read at once (ReadError) and the dispatcher's
        disconnect watch cancels the forward (``km.dispatch.forward``) whatever happened to the
        /release. Idle keep-alive connections are left to ``close()``. Returns how many were cut.

        The connection objects are httpcore's (``ConnectionPool.connections``, each connection's
        ``_connection._network_stream``); any shape this does not recognise — a test's MockTransport, a
        future httpcore — is skipped, never raised: this is containment, not the job's result. NEVER
        raises."""
        cut = 0
        try:
            pool = getattr(getattr(self._client, "_transport", None), "_pool", None)
            conns = list(getattr(pool, "connections", None) or ())
        except Exception:  # noqa: BLE001 — containment must never fail a teardown
            return 0
        for conn in conns:
            try:
                if conn.is_idle() or conn.is_closed():
                    continue
                stream = getattr(getattr(conn, "_connection", None), "_network_stream", None)
                sock = stream.get_extra_info("socket") if stream is not None else None
                if sock is None:
                    continue
                sock.shutdown(socket.SHUT_RDWR)
                cut += 1
            except Exception:  # noqa: BLE001 — one unreadable / already-gone connection is skipped
                continue
        return cut

    def _chat(
        self,
        messages: list[dict],
        *,
        model: str,
        max_tokens: int,
        temperature: float | None,
        logprobs: bool = False,
        extra_body: dict | None = None,
        read_timeout_s: float | None = None,
    ) -> dict:
        # OI-68: merge order is LOAD-BEARING. ``extra_body`` goes in FIRST and the core
        # request keys are written over it, so an extra_body key can only ADD to the body,
        # never override ``model``/``messages``/``max_tokens``/``temperature``. Before this
        # flip a future extra_body key named "temperature" would have silently unpinned the
        # extractor's determinism-critical 0.0 (and a stray "model" would have misrouted the
        # request past the endpoint arbitration). The ONLY change here is the ordering.
        # ``temperature=None`` = the body carries NO temperature key (a route that rejects sampling
        # parameters, e.g. Claude behind km-verify), an extra_body one included.
        body: dict = {}
        if extra_body:
            body.update(extra_body)
        body.update({"model": model, "messages": messages, "max_tokens": max_tokens})
        if temperature is None:
            body.pop("temperature", None)
        else:
            body["temperature"] = temperature
        if logprobs:
            body["logprobs"] = True
        _render_reasoning(body, model, self.km_generate_thinking_budget, self.reasoning_table)
        resp = self._post(
            f"{self._openai_base}/chat/completions", body, read_timeout_s=read_timeout_s
        )
        payload = resp.json()
        # Observability only (see ``last_usage``): a COPY, so a caller holding the block
        # cannot mutate anything the parser still owns, and an absent/odd-shaped ``usage``
        # CLEARS rather than leaves the previous call's numbers standing.
        usage = payload.get("usage")
        self.last_usage = dict(usage) if isinstance(usage, dict) else None
        # OI-392: the per-JOB token sums are fed HERE, where `usage` is parsed for the caller.
        # (XBATCH 6A, R-120-4: the per-CALL ledger now also carries prompt/completion tokens and
        # the finish reason — scalars only, read by ``_outcome_fields`` under the "no bodies" rule
        # as amended by citation; body capture stays the off-by-default lever below.)
        # ``_stream_chat`` never parses a usage block (the composer path, retrieval-only), so a
        # streamed call is recorded TOKEN-LESS by design rather than silently as zero.
        self.job_usage.note_tokens(model=str(body.get("model") or ""), usage=self.last_usage)
        # OI-392's body capture, and the ONLY site that writes one. It is here for the same
        # reason the tokens are: this is where the request body and the decoded response both
        # exist. OFF in code and in km.toml — an operator who flips it after W8-4 gets bodies,
        # and an operator who does not gets a NULL column, never a lever that silently captures
        # nothing (which is what an unwired policy surface would have been).
        if self.timeline_policy.capture_bodies:
            cap = self.timeline_policy.capture_bodies_max_bytes
            try:
                self.job_usage.note_body(kind="prompt", text_=json.dumps(body), cap_bytes=cap)
                self.job_usage.note_body(
                    kind="response", text_=json.dumps(payload["choices"][0]), cap_bytes=cap
                )
            except Exception as exc:  # noqa: BLE001 — telemetry must never break a model call
                logger.warning("timeline: body capture failed (swallowed): %s", exc)
        return payload["choices"][0]

    @staticmethod
    def _finish_signals(choice: dict) -> tuple[str | None, str | None]:
        """Extract the runaway-abort truth the LiteLLM gateway hides.

        vLLM's ``repetition_detection`` aborts a degenerate loop scheduler-side with
        ``finish_reason="repetition"`` / ``stop_reason="repetition_detected"``, but the
        gateway REWRITES the OpenAI ``finish_reason`` back to ``"stop"`` — the signal
        survives ONLY at ``choices[0].provider_specific_fields`` (``stop_reason`` and
        ``native_finish_reason``). Returns ``(finish_reason, stop_reason)`` where
        finish_reason prefers ``native_finish_reason`` when present. Every level is
        guarded — provider_specific_fields is routinely absent (e.g. via MockTransport).

        An Anthropic route is different: LiteLLM keeps a refusal's raw ``stop_reason`` on the MESSAGE's
        ``provider_specific_fields`` (read in LiteLLM v1.108.31, ``llms/anthropic/chat/transformation.py``), so
        that is the fallback for ``stop_reason`` when the choice names none.
        """
        psf = choice.get("provider_specific_fields")
        psf = psf if isinstance(psf, dict) else {}
        native = choice.get("native_finish_reason")
        if native is None:
            native = psf.get("native_finish_reason")
        finish_reason = native if native is not None else choice.get("finish_reason")
        stop_reason = psf.get("stop_reason")
        if stop_reason is None:
            message = choice.get("message")
            mpsf = message.get("provider_specific_fields") if isinstance(message, dict) else None
            stop_reason = mpsf.get("stop_reason") if isinstance(mpsf, dict) else None
        return finish_reason, stop_reason

    # --------------------------------------------------------------- methods

    def embed_texts(
        self,
        texts: list[str],
        *,
        model: str | None = None,
        dimensions: int | None = None,
        read_timeout_s: float | None = None,
        on_slice: Callable[[], None] | None = None,
        extra_body: dict | None = None,
    ) -> list[list[float]]:
        """Embed texts via the OpenAI /embeddings route, auto-batched at embed_batch (64).

        ``model=None`` resolves to the phase-correct text endpoint
        ``km-embed-text-{ingestion|retrieval}`` via ``embed_text_model(self.config)``
        (docs/model-mapping.md). Visual TEXT queries pass ``model=embed_visual_model(cfg)``
        with MRL ``dimensions`` on this same route (D-IMPL-12); only IMAGE inputs need
        `embed_visual_image`.

        ``on_slice`` (OI-139) fires ON THE CALLING THREAD strictly BETWEEN inner slices —
        never before the first request, never after the last. Each slice is its own
        ×3-attempt ``_post`` chain, so a caller that only ticks between OUTER batches has a
        no-heartbeat window spanning EVERY slice (measured worst 3,612 s, over the
        H < 0.5 × ``[orchestrator].stale_running_timeout_s`` = 3,600 s rule; the reaper
        could requeue a live embed job). ``embed_batch`` cannot fix that from config —
        ``slice_size`` derives from the SAME key, so a full outer batch always splits
        N−2 + 2 (km.toml's retraction note). Pass ``ctx.heartbeat`` from a stage; the
        orchestrator heartbeat is throttled to 60 s, so extra calls are nearly free.
        ``None`` (the default) is exactly today's behaviour — no other caller changes.

        ``extra_body`` merges extra TOP-LEVEL fields into every /embeddings request of
        this call (same contract as :meth:`generate`, same OI-68 ordering: it can only
        ADD keys, never rewrite ``model``/``input``/``dimensions``). ``None`` — the
        default and what every worker call site passes — produces a byte-identical
        request body to the pre-kwarg one. Its one caller today is the eval no-cache
        wrapper (``km.evalx.adapters_live_claims._NoCacheLLM``), which re-asserts the
        LiteLLM cache buster eval-side so an eval's immunity does not silently depend
        on the client default below staying true (OI-118 / OI-57).
        """
        if model is None:
            model = embed_text_model(self.config)
        if not texts:
            return []
        batch_size = configured_embed_batch(self.config)
        integrity_on = bool(self._embed_cfg("integrity_check", False))
        # `embed_batch` is the REQUEST size in sequences, sentinels included: the serve's
        # owner-stated --max-num-seqs (R-122-23/24). The payload is that minus the sentinel
        # copies the request carries — 0 in production since R-122-38 (8 real texts), 2 only
        # with `[embeddings].integrity_sentinels` on (6 + 2). One helper, shared with the
        # embed stage's outer batch, so a stage batch is exactly one request.
        n_sentinels = embed_text_sentinels(self.config)
        slice_size = embed_request_payload(batch_size, n_sentinels)
        out: list[list[float]] = []
        for slice_index, start in enumerate(range(0, len(texts), slice_size)):
            # OI-139: tick BETWEEN slices (not before the first, not after the last — the
            # caller owns its own outer-batch tick). Runs on the CALLING thread by
            # construction: this loop is serial and every caller is single-threaded here.
            if slice_index and on_slice is not None:
                on_slice()
            batch = texts[start : start + slice_size]
            if integrity_on and len(batch) > 1:
                out.extend(
                    self._embed_batch_checked(
                        batch,
                        model,
                        dimensions,
                        start,
                        read_timeout_s=read_timeout_s,
                        extra_body=extra_body,
                        sentinels=n_sentinels > 0,
                    )
                )
            else:
                out.extend(
                    self._embed_batch_plain(
                        batch,
                        model,
                        dimensions,
                        start,
                        read_timeout_s=read_timeout_s,
                        extra_body=extra_body,
                    )
                )
        return out

    def _embed_cfg(self, key: str, default: object) -> object:
        return (self.config.toml.get("embeddings") or {}).get(key, default)

    def _embed_cfg_float(self, key: str, default: float) -> float:
        """`[embeddings].<key>` as a float — a non-numeric toml value is a config error.

        The integrity knobs are all tolerances/thresholds; a string or table there would
        otherwise surface as a bare TypeError deep inside an embed batch.
        """
        value = self._embed_cfg(key, default)
        if not isinstance(value, int | float | str):
            raise ConfigError(f"[embeddings].{key} must be a number, got {type(value).__name__}")
        return float(value)

    def _embed_cfg_int(self, key: str, default: int) -> int:
        """`[embeddings].<key>` as an int (see `_embed_cfg_float`)."""
        value = self._embed_cfg(key, default)
        if not isinstance(value, int | float | str):
            raise ConfigError(f"[embeddings].{key} must be an integer, got {type(value).__name__}")
        return int(value)

    def _post_embeddings(
        self,
        inputs: list[str],
        model: str,
        dimensions: int | None,
        start: int,
        *,
        read_timeout_s: float | None = None,
        extra_body: dict | None = None,
    ) -> list[list[float]]:
        """POST one /embeddings request; return vectors sorted by response index."""
        # OI-118/OI-125 (session 19): LiteLLM's embedding response cache merges PARTIAL
        # cache hits by list position (not by index) and then rewrites the indices, so a
        # partial hit can return another input's vector in a slot — the exact wrong-slot
        # class the OI-116 sentinels keep catching, and undetectable via the index sort
        # below. Bust the cache on every request, mirroring extract/OCR (D-IMPL-112).
        # Endgame is gateway-side: caching disabled for km-embed-* aliases (OI-153 ext).
        body: dict = {"model": model, "input": inputs}
        if dimensions is not None:
            body["dimensions"] = dimensions
        body["cache"] = {"no-cache": True}
        # OI-68 in the same spirit as ``_chat``: ``extra_body`` may only ADD to the body —
        # the routing keys are filtered out, so a caller cannot redirect ``model``, swap
        # ``input``, or inject a ``dimensions`` this call did not ask for. It MAY restate
        # ``cache`` (that is the eval wrapper's whole job). With ``extra_body=None`` — every
        # worker/ingestion call site — the body is byte-identical to the pre-kwarg one,
        # including key order.
        if extra_body:
            body.update({k: v for k, v in extra_body.items() if k not in _EMBED_RESERVED_BODY_KEYS})
        try:
            resp = self._post(
                f"{self._openai_base}/embeddings", body, read_timeout_s=read_timeout_s
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 400 and _is_context_overflow_body(exc.response.text):
                raise EmbedInputTooLong(
                    f"{model}: embedding input over the model context window "
                    f"(batch starting at item {start}). Chunk-route inputs are capped by "
                    "the chunker (OI-9), so if this batch came from the chunk stage the "
                    "cap or the served window has drifted; page-markdown callers "
                    "(synth.revision) catch this and shrink-retry by design (OI-93)."
                ) from exc
            raise
        payload = resp.json()
        # OI-392 (review MINOR-1): the embeddings path DOES reach the ledger — it issues through
        # `_post`, which passes `granted`/`ticket`, so busy_ms and the engine key are right and
        # the busy/wait/latency identity holds here too. What it did NOT feed is TOKENS: the usage
        # block is parsed in `_chat`, which an embeddings call never enters. Fed here, so an embed
        # job's row carries its prompt-token spend instead of a silent zero.
        self.job_usage.note_tokens(model=model, usage=payload.get("usage"))
        data = sorted(payload["data"], key=lambda d: d["index"])
        return [d["embedding"] for d in data]

    def _embed_batch_plain(
        self,
        batch: list[str],
        model: str,
        dimensions: int | None,
        start: int,
        *,
        read_timeout_s: float | None = None,
        extra_body: dict | None = None,
    ) -> list[list[float]]:
        vecs = self._post_embeddings(
            batch, model, dimensions, start, read_timeout_s=read_timeout_s, extra_body=extra_body
        )
        if len(vecs) != len(batch):
            raise LLMError(
                f"{model}: expected {len(batch)} embeddings, got {len(vecs)} "
                f"(batch starting at item {start})"
            )
        return vecs

    def _load_sentinel_reference(self, model: str) -> list[float] | None:
        """Load the pinned sentinel reference vector for `model` (cached; None if absent).

        Reads ``src/km/common/data/embed_sentinel_<model>.json`` =
        ``{"model", "dim", "vector", …}``. Missing file -> None (C2b is skipped; the
        reference-free C2a still runs). A read/parse error also degrades to None.
        """
        if model in _SENTINEL_REF_CACHE:
            return _SENTINEL_REF_CACHE[model]
        path = _sentinel_reference_path(model)
        vec: list[float] | None = None
        unreadable: str | None = None
        try:
            if path.exists():
                doc = json.loads(path.read_text(encoding="utf-8"))
                v = doc.get("vector")
                if isinstance(v, list) and v:
                    vec = [float(x) for x in v]
                else:
                    unreadable = "no usable 'vector' key"
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("embed integrity: unreadable sentinel reference %s: %s", path, exc)
            unreadable = type(exc).__name__  # TYPE NAME ONLY — T10-DA-1
            vec = None
        if unreadable is not None:
            # ⚠ A MISSING pin records NOTHING: absence is already surfaced by the `km status`
            # pin line and is a legitimate pre-`embed-probe` state. Only a pin that is PRESENT
            # but unusable makes the C2b integrity leg a silent no-op — the CANARY's and the
            # re-pin's leg (production text requests load the pin only with the R-122-38
            # `[embeddings].integrity_sentinels` lever on).
            record_degradation(
                "embed.sentinel_unreadable",
                severity="fail",
                subject_type="endpoint",
                subject_id=model,
                detail={"path": str(path), "reason": unreadable},  # never the file content
            )
        _SENTINEL_REF_CACHE[model] = vec
        return vec

    def _embed_batch_checked(
        self,
        batch: list[str],
        model: str,
        dimensions: int | None,
        start: int,
        *,
        read_timeout_s: float | None = None,
        extra_body: dict | None = None,
        sentinels: bool = True,
    ) -> list[list[float]]:
        """Multi-item embed with the OI-116 integrity check + retry-once-then-raise.

        ``sentinels=False`` (the production shape since R-122-38): the request is the batch
        itself, the pin is NOT loaded, and the response is checked for C1 (unit norm over the
        real vectors), C3 (duplicates) and the count — C2a / C2b need the sentinel copies and
        are skipped. ``sentinels=True`` is the OI-116 head/tail wrap, byte-identical to the
        pre-R-122-38 path. The inline_* rows say which shape failed (``detail.sentinels``).

        OI-1036: when EVERY failure of an attempt is a C3 duplicate, the flagged texts are
        re-embedded one per request (:meth:`_solo_confirm_duplicates`); a hit the solo legs
        confirm as the model's own answer is excused and recorded as a PASSED
        ``inline_recovered`` row whose ``detail.solo_confirm`` carries the cosines. Otherwise
        the solo reading joins the failures and the retry-once-then-raise path is unchanged.
        """
        from km.common import embed_health

        if sentinels:
            inputs = [EMBED_SENTINEL] + list(batch) + [EMBED_SENTINEL]
            reference = self._load_sentinel_reference(model)
        else:
            inputs = list(batch)
            reference = None
        tol = self._embed_cfg_float("integrity_unit_norm_tol", 1e-3)
        pair_min = self._sentinel_pair_min(model)
        ref_min = self._embed_cfg_float("integrity_sentinel_cos_min", 0.999)
        dup_max = self._embed_cfg_float("integrity_dup_cos_max", 0.99999)
        dup_text_exempt = self._embed_cfg_float("integrity_dup_text_sim_exempt", 0.9)
        retries = self._embed_cfg_int("integrity_retries", 1)

        attempt = 0
        last_failures: list[dict] = []
        while True:
            vecs = self._post_embeddings(
                inputs,
                model,
                dimensions,
                start,
                read_timeout_s=read_timeout_s,
                extra_body=extra_body,
            )
            if len(vecs) != len(inputs):
                shape = "sentinel-wrapped batch" if sentinels else "batch"
                raise LLMError(
                    f"{model}: expected {len(inputs)} embeddings, got {len(vecs)} "
                    f"({shape} starting at item {start})"
                )
            # Stale reference: dim changed under us -> WARN + skip C2b (never hard-fail).
            ref = reference
            if ref is not None and len(ref) != len(vecs[0]):
                logger.warning(
                    "embed integrity: sentinel reference for %s has dim %d != response dim %d "
                    "— treating as STALE, skipping identity check",
                    model,
                    len(ref),
                    len(vecs[0]),
                )
                ref = None
            head, tail, real = (vecs[0], vecs[-1], vecs[1:-1]) if sentinels else (None, None, vecs)
            failures = _check_embed_response(
                head,
                tail,
                real,
                batch,
                reference=ref,
                unit_norm_tol=tol,
                sentinel_pair_cos_min=pair_min,
                sentinel_cos_min=ref_min,
                dup_cos_max=dup_max,
                dup_text_sim_exempt=dup_text_exempt,
            )
            if failures and all(f.get("check") == "duplicate" for f in failures):
                # OI-1036: a C3 hit on two DISTINCT texts is either a slot fault or two near-copies
                # the model genuinely maps to one vector. Ask the engine each text ALONE and decide.
                confirm = self._solo_confirm_duplicates(
                    failures,
                    batch,
                    real,
                    model,
                    dimensions,
                    unit_norm_tol=tol,
                    same_text_cos_min=ref_min,
                    read_timeout_s=read_timeout_s,
                    extra_body=extra_body,
                )
                if confirm["excused"]:
                    logger.warning(
                        "embed integrity: %s C3 duplicate(s) at batch offset %d EXCUSED by the solo "
                        "re-embed (OI-1036: each text alone reproduces its batched vector; the "
                        "control text does not collide): %s",
                        model,
                        start,
                        failures,
                    )
                    self._record_embed_event(
                        embed_health,
                        model=model,
                        kind="inline_recovered",
                        passed=True,
                        n_inputs=len(batch),
                        checks=failures,
                        detail={
                            "batch_offset": start,
                            "attempts": attempt + 1,
                            "sentinels": sentinels,
                            "solo_confirm": confirm,
                        },
                    )
                    return real
                failures = [*failures, {"check": "duplicate_solo_confirm", **confirm}]
            if not failures:
                if attempt > 0:
                    logger.warning(
                        "embed integrity: %s recovered on retry (batch offset %d); "
                        "first-attempt failures=%s",
                        model,
                        start,
                        last_failures,
                    )
                    self._record_embed_event(
                        embed_health,
                        model=model,
                        kind="inline_recovered",
                        passed=True,
                        n_inputs=len(batch),
                        checks=last_failures,
                        detail={
                            "batch_offset": start,
                            "attempts": attempt + 1,
                            "sentinels": sentinels,
                        },
                    )
                return real
            last_failures = failures
            if attempt >= retries:
                self._record_embed_event(
                    embed_health,
                    model=model,
                    kind="inline_failed",
                    passed=False,
                    n_inputs=len(batch),
                    checks=failures,
                    detail={"batch_offset": start, "attempts": attempt + 1, "sentinels": sentinels},
                )
                raise EmbedIntegrityError(_integrity_message(model, failures, start))
            attempt += 1

    def _solo_confirm_duplicates(
        self,
        failures: list[dict],
        batch: list[str],
        real: list[list[float]],
        model: str,
        dimensions: int | None,
        *,
        unit_norm_tol: float,
        same_text_cos_min: float,
        read_timeout_s: float | None = None,
        extra_body: dict | None = None,
    ) -> dict:
        """OI-1036: decide a C3 duplicate hit by re-embedding each flagged text in its OWN request.

        The fault C3 exists for (OI-116 slot corruption, OI-118 LiteLLM's positional merge of
        cached and fresh vectors) puts ANOTHER input's vector in a slot of a multi-input request.
        A one-input request has no other slot, so it cannot carry that fault. A flagged pair is
        EXCUSED (returned ``excused: True``) only when all three legs hold:

        1. each flagged text's solo vector is unit-norm (C1's tolerance) and matches its OWN
           batched vector (cos >= ``same_text_cos_min``): the batch put the right vector in the
           slot — a slot swap fails here, since the slot holds the other text's vector;
        2. the two solo vectors of every flagged pair still collide (cos >= the same bar): the
           collision is the model's own answer for those two texts;
        3. one solo embed of an unrelated control text (``EMBED_SENTINEL``) is unit-norm and does
           NOT collide with any flagged solo vector (cos < the same bar): a server that answers
           every request with one stale or shared vector would otherwise "confirm" itself in
           legs 1 and 2.

        ``same_text_cos_min`` is ``[embeddings].integrity_sentinel_cos_min`` (0.999): the bar
        the canary's C2b already applies to the SAME text embedded in a batched request vs its
        solo-captured pin (``km embed-probe --repin`` captures the pin with :meth:`solo_embed`),
        so it is the measured cross-request-shape bar of this arm, not a new number. Distinct
        real texts read far below it (km.toml: the real-data max is 0.7779).

        NEVER excused, with no solo request: a collapse that spans EVERY distinct input of the
        request (``collapse_spans_every_slot``). Such a request has no unflagged slot to vouch
        for the serve, and a two-input request of genuine twins fails as before OI-1036.

        LAYOUT ASSUMPTION (PLANE.01, review m4): the three legs compare answers of ONE engine.
        Every embed alias is served today by one engine (``[dispatch.engines]``, one deployment
        behind each LiteLLM name), so the batch, the solos and the control reach the same serve.
        If an alias were ever served by two deployments, a whole-engine shared-vector fault on one
        of them could pass leg 3 whenever the control landed on the healthy one; the
        every-slot refusal above, the canary and ``km embed-dup-scan`` still see that engine, but
        re-read this assumption before serving an embed alias on more than one deployment.

        The solo requests carry the caller's ``extra_body`` and ``read_timeout_s`` (review m1:
        the eval no-cache wrapper's re-assertion reaches them too).

        Cost: one request per distinct flagged text plus one control, only on a C3 hit (a clean
        batch makes none). A solo request that fails (``LLMError`` / ``httpx.HTTPError``) is
        NOT excused (``reason`` names the type); anything else propagates as from any request.
        The returned dict carries indices and cosines only, never text.
        """
        import numpy as np

        def _cos(a: list[float], b: list[float]) -> float:
            va, vb = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
            na, nb = float(np.linalg.norm(va)), float(np.linalg.norm(vb))
            if na == 0.0 or nb == 0.0:
                return 0.0
            return float(np.dot(va, vb) / (na * nb))

        def _unit_ok(v: list[float]) -> bool:
            return abs(float(np.linalg.norm(np.asarray(v, dtype=float))) - 1.0) <= unit_norm_tol

        pairs = [(int(f["i"]), int(f["j"])) for f in failures]
        idx = sorted({k for p in pairs for k in p})
        out: dict = {"excused": False, "bar": same_text_cos_min, "n_solo_requests": 0}
        if len(idx) >= len(set(batch)):
            out["reason"] = "collapse_spans_every_slot"
            return out
        if any(batch[k] == EMBED_SENTINEL for k in idx):
            out["reason"] = "flagged_text_is_control"
            return out

        def _solo(text: str) -> list[float]:
            vecs = self._post_embeddings(
                [text], model, dimensions, 0, read_timeout_s=read_timeout_s, extra_body=extra_body
            )
            out["n_solo_requests"] += 1
            if len(vecs) != 1:
                raise LLMError(f"{model}: expected 1 embedding, got {len(vecs)}")
            return vecs[0]

        solo: dict[int, list[float]] = {}
        try:
            for k in idx:
                solo[k] = _solo(batch[k])
            control = _solo(EMBED_SENTINEL)
        except (LLMError, httpx.HTTPError) as exc:
            out["reason"] = f"solo_request_failed:{type(exc).__name__}"
            return out
        legs1 = {k: round(_cos(solo[k], real[k]), 6) for k in idx}
        legs2 = [{"i": i, "j": j, "cos": round(_cos(solo[i], solo[j]), 6)} for i, j in pairs]
        control_max = max(_cos(control, solo[k]) for k in idx)
        out.update(
            solo_vs_batch_cos=legs1,
            solo_pair_cos=legs2,
            control_max_cos=round(control_max, 6),
        )
        if not all(_unit_ok(solo[k]) for k in idx) or not _unit_ok(control):
            out["reason"] = "solo_not_unit_norm"
        elif any(c < same_text_cos_min for c in legs1.values()):
            out["reason"] = "solo_differs_from_batched_slot"
        elif any(p["cos"] < same_text_cos_min for p in legs2):
            out["reason"] = "solo_vectors_do_not_collide"
        elif control_max >= same_text_cos_min:
            out["reason"] = "control_collides"
        else:
            out["excused"] = True
        return out

    @staticmethod
    def _record_embed_event(embed_health_mod, **kwargs) -> None:
        """Persist an integrity event; never let telemetry break the stage (OI-116)."""
        try:
            embed_health_mod.record_event(**kwargs)
        except Exception as exc:  # noqa: BLE001 — telemetry must not propagate
            logger.warning("embed integrity: record_event failed (swallowed): %s", exc)

    def _sentinel_pair_min(self, model: str) -> float:
        """Per-ARM C2a floor (OI-209, owner-ratified 2026-08-16).

        The visual family (``km-embed-visual-*``) is served non-batch-invariantly: the two
        same-input sentinel slots diverge at a content-deterministic cos ~0.9996 on EVERY
        gpu-host batch (was ~1/15 on the Sparks) — semantically irrelevant (self-agreement
        ≥0.9987 vs the 0.7779 real-content max) but permanently red under the shared
        0.9999 floor. ``integrity_sentinel_pair_cos_min_visual`` loosens ONLY the visual
        arm's C2a; text keeps the base key, and C2b/C3 are untouched on both arms.
        Absent key -> base value, so the loosening is an explicit km.toml declaration.
        """
        base = self._embed_cfg_float("integrity_sentinel_pair_cos_min", 0.9999)
        if "visual" in model:
            return self._embed_cfg_float("integrity_sentinel_pair_cos_min_visual", base)
        return base

    def _integrity_kwargs(self, model: str) -> dict:
        return {
            "unit_norm_tol": self._embed_cfg_float("integrity_unit_norm_tol", 1e-3),
            "sentinel_pair_cos_min": self._sentinel_pair_min(model),
            "sentinel_cos_min": self._embed_cfg_float("integrity_sentinel_cos_min", 0.999),
            "dup_cos_max": self._embed_cfg_float("integrity_dup_cos_max", 0.99999),
        }

    def probe_embedding_endpoint(
        self,
        *,
        model: str,
        dimensions: int | None = None,
        filler: list[str] | None = None,
        use_reference: bool = True,
        served_errors_as_failures: bool = False,
        already_answered: bool = False,
    ) -> tuple[list[dict], int]:
        """Post the sentinel-wrapped known-answer fillers; return (failures, response_dim).

        The standing-canary primitive (OI-116): unlike ``embed_texts`` this returns the
        failure descriptors instead of raising, so ``km embed-probe`` can record every
        trial (pass or fail) to km.embed_probe and exit nonzero on any failure.
        ``use_reference=False`` skips C2b (the re-pin gate's reference-free C2a/C1/C3 read —
        OI-519: the pin being replaced must not gate its own replacement).

        Plan EMBEDCAP ROW 1 part A (R-122-24): the fillers go as SERIAL requests of sentinel +
        ``embed_request_payload(embed_batch, 2)`` fillers + sentinel — never one body wider
        than ``embed_batch`` (the old 32-input body queued 24 sequences inside vLLM at cap 1).
        Each request keeps its own sentinel pair, so C2a / C2b / C1 / C3 keep their meaning
        per request; the canary keeps its sentinels whatever ``[embeddings].integrity_sentinels``
        says (R-122-38 relies on it). Failures are aggregated across the requests: a vector
        slot / duplicate index is the FILLER index (offset by the request's start), and when
        more than one request is sent every descriptor also names its ``request`` (0-based). A
        count miss in one request is reported and the remaining requests still run. With every
        filler fitting one request the descriptors are exactly the pre-split ones.

        ``served_errors_as_failures`` (``km embed-probe``, R-142-104 (4) review MAJOR-1): once any
        request has answered, the endpoint is served, so an exception from a LATER request is a
        scored failure of a served endpoint, never "no served endpoint": it is appended as
        ``{"check": "transport_after_served", "error_type", "error", "request"}`` (the soft
        failures already collected are kept) and the call returns. "Answered" counts this call's
        requests and, with ``already_answered`` (the caller's family answered on an EARLIER trial,
        re-review MINOR-1), that earlier answer too, so even this call's first request is then
        scored. Without that, an exception on the first request still propagates (the caller
        classifies it). Default False keeps the raise-on-any-error contract for the other callers
        (re-pin gate, model validator); ``already_answered`` alone changes nothing.

        Every answered request's vector length is compared with the call's first answered request
        (re-review MINOR-3): a change appends ``{"check": "dimension", "reason":
        "changed_between_requests", "first_dim", "dim", "request"}``. The returned ``dim`` stays
        the first answered request's.
        """
        fill = list(filler) if filler is not None else list(DEFAULT_PROBE_FILLER)
        per = embed_request_payload(
            configured_embed_batch(self.config), EMBED_SENTINELS_PER_REQUEST
        )
        starts = list(range(0, len(fill), per)) or [0]
        multi = len(starts) > 1
        ref = self._load_sentinel_reference(model) if use_reference else None
        kwargs = self._integrity_kwargs(model)
        failures: list[dict] = []
        dim = 0
        answered = already_answered
        for r, start in enumerate(starts):
            part = fill[start : start + per]
            inputs = [EMBED_SENTINEL] + part + [EMBED_SENTINEL]
            try:
                vecs = self._post_embeddings(inputs, model, dimensions, start)
            except Exception as exc:  # noqa: BLE001 — re-raised unless the endpoint already answered
                if not (served_errors_as_failures and answered):
                    raise
                failures.append(
                    {
                        "check": "transport_after_served",
                        "error_type": type(exc).__name__,
                        "error": str(exc)[:500],
                        "request": r,
                    }
                )
                break
            answered = True
            tag = {"request": r} if multi else {}
            if vecs and not dim:
                dim = len(vecs[0])
            elif vecs and len(vecs[0]) != dim:
                failures.append(
                    {
                        "check": "dimension",
                        "reason": "changed_between_requests",
                        "first_dim": dim,
                        "dim": len(vecs[0]),
                        **tag,
                    }
                )
            if len(vecs) != len(inputs):
                failures.append(
                    {"check": "count", "expected": len(inputs), "got": len(vecs), **tag}
                )
                continue
            req_ref = ref if (ref is not None and len(ref) == len(vecs[0])) else None
            if ref is not None and len(ref) != len(vecs[0]):
                # Post-ING-1 (D): on the CANARY path a pin/response dimension mismatch is a reference MISS, never a
                # silent skip — a dimension move can never turn the canary green (the request-time integrity path
                # keeps its WARN + skip; this is the probe only). Dimension = a weights move: STOP + one owner line.
                failures.append(
                    {
                        "check": "sentinel_reference",
                        "reason": "dimension_changed",
                        "pinned_dim": len(ref),
                        "live_dim": len(vecs[0]),
                        **tag,
                    }
                )
            for f in _check_embed_response(
                vecs[0], vecs[-1], vecs[1:-1], part, reference=req_ref, **kwargs
            ):
                f = dict(f)
                if isinstance(f.get("slot"), int):
                    f["slot"] = f["slot"] + start
                if f.get("check") == "duplicate":
                    f["i"] = f["i"] + start
                    f["j"] = f["j"] + start
                failures.append({**f, **tag})
        return failures, dim

    def solo_embed(self, text: str, *, model: str, dimensions: int | None = None) -> list[float]:
        """Embed a single text as a 1-item request (no sentinels). For the pin acts (OI-519)."""
        vecs = self._post_embeddings([text], model, dimensions, 0)
        if len(vecs) != 1:
            raise LLMError(f"{model}: expected 1 embedding, got {len(vecs)}")
        return vecs[0]

    def served_model_fingerprint(self, model: str) -> str | None:
        """Best-effort served-model identity from GET /v1/models (OI-116).

        The LiteLLM gateway returns only an OpenAI stub ({id, created:1677610602,
        owned_by:'openai'}) with NO real fingerprint, so this is stored as opaque
        best-effort metadata only — stale-reference detection does NOT rely on it
        (it uses dim mismatch + the reference-free C2a leg instead).
        """
        try:
            resp = self._post_get(f"{self._openai_base}/models")
            data = resp.json().get("data") or []
            for row in data:
                if isinstance(row, dict) and row.get("id") == model:
                    return json.dumps({k: row.get(k) for k in ("id", "created", "owned_by")})
        except Exception as exc:  # noqa: BLE001 — best-effort metadata only
            logger.warning("served_model_fingerprint(%s) failed (ignored): %s", model, exc)
            record_degradation(
                "llm.served_model_fingerprint_lost",
                severity="info",
                subject_type="endpoint",
                subject_id=model,
                detail=exception_detail(exc),
            )
        return None

    def _post_get(self, url: str) -> httpx.Response:
        self.require_ready()
        headers = {"Authorization": f"Bearer {self.api_key}"}
        resp = self._client.get(url, headers=headers)
        resp.raise_for_status()
        return resp

    def embed_visual_image(
        self, image_path: Path, *, dimensions: int | None, read_timeout_s: float | None = None
    ) -> list[float]:
        """Embed an IMAGE via the /vllm/embeddings passthrough (D-IMPL-12).

        The OpenAI embeddings route cannot carry an image (it would silently embed the
        data-URI *text*); the passthrough forwards the vLLM-native messages body, with
        the MRL ``dimensions`` carried in the body. ``dimensions=None`` omits the param
        and returns the NATIVE (4096-d) vector — used by the OI-8/B1 dim study only;
        pipeline callers always pass the pinned dim explicitly.

        Any **400** is re-raised as ``EmbedInputTooLong``. This route carries the largest
        uncapped inputs in the system (page renders and figure crops are not resized
        client-side — 44 live crops are 16,384–48,440 vision tokens pre-resize against a
        16,384 window), and it previously had NO ``try/except``: a raw ``HTTPStatusError``
        is not caught by ``embed.py``, so the orchestrator retried the IDENTICAL
        over-window request until the attempt budget ran out. Unlike the text route the
        message is not matched — the passthrough's 400 bodies are not the OpenAI wording,
        and a 400 on a fixed body (model + one image + a fixed instruction) is an input
        problem by elimination. Non-400 errors propagate unchanged — a generic 500 is NEVER read
        as a refusal.

        OI-615 / D-300: before the body is built, ``_visual_precheck`` refuses an image whose
        aspect ratio is over the engine's ``MAX_RATIO`` (``EmbedInputTooLong`` with
        ``precheck_reason`` set, no request sent): through the passthrough the engine's 400 for it
        arrives as a 500, so only a client-side check reaches the OI-615 skip path.
        """
        _visual_precheck(image_path, embed_visual_model(self.config))
        body: dict = {
            "model": embed_visual_model(self.config),
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": _image_data_uri(image_path)}},
                        {"type": "text", "text": VISUAL_IMAGE_INSTRUCTION},
                    ],
                }
            ],
        }
        if dimensions is not None:
            body["dimensions"] = dimensions
        # OI-607 (the OI-57 / OI-118 class): bust the gateway cache on the image body exactly as
        # ``_post_embeddings`` does on every text body. The gateway-side km-embed-* cache disable
        # stays the primary half; this is the client half. The dispatcher forwards the RAW body
        # bytes, so the key reaches the gateway unchanged.
        body["cache"] = {"no-cache": True}
        try:
            resp = self._post(
                f"{self._gateway_root}/vllm/embeddings", body, read_timeout_s=read_timeout_s
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 400:
                raise EmbedInputTooLong(
                    f"{body['model']}: visual embed rejected with 400 for {image_path.name} "
                    "— the image is over the model context window (page renders and figure "
                    "crops are not capped client-side; brief sec 8 rows 6/7). Retrying the "
                    "identical request cannot help. Body withheld (OI-1196): "
                    f"{text_shape(exc.response.text)}"
                ) from exc
            raise
        return resp.json()["data"][0]["embedding"]

    def embed_visual_images(
        self,
        image_paths: Sequence[Path],
        *,
        dimensions: int | None,
        read_timeout_s: float | None = None,
    ) -> list[list[float]]:
        """Embed several IMAGES, one /vllm/embeddings body per <= ``VISUAL_EMBED_GROUP`` images.

        Plan EMBEDCAP ROW 2 branch M (owner rulings R-122-23/24): the visual serve takes a body
        whose ``messages`` is a LIST OF CONVERSATIONS (one ``[{"role": "user", "content":
        [image, instruction]}]`` per image) and returns one vector per conversation, ordered by
        index — shape B, accepted live through the dispatcher at rehearsal step 1
        (eval/reports/session-123/embedcap-step1/STEP1-RESULT.txt). Bodies go SERIALLY (one
        request in flight; with the dispatcher's visual cap 1 the engine holds at most one batch
        of max-num-seqs). Every body carries the OI-607 cache key. Returns the vectors in input
        order. A one-image group is ``embed_visual_image``'s own body.

        The vector COUNT is mandatory: a body answered with any other number of vectors (a FUSED
        multi-image embedding answers 1) raises ``LLMError``. No C1 / C3 on the image path (R-122-38
        rules them for text; decorative repeats would false-fail a C3 here).

        Isolate: ANY HTTP status error on a multi-image body (the passthrough answers 500, not
        400, to a malformed multimodal body; ``_post`` has already spent its own retries on a 5xx)
        retries that group's images SINGLY through ``embed_visual_image``, in order, so its known
        400 -> ``EmbedInputTooLong`` classification names the one bad image and a non-400 failure
        of a single propagates as there. The batched attempt's tickets are already handed back
        (each ``_post`` attempt's forward completed), so the singles cannot wait on them. A
        transport error (no response) is not an HTTP status and propagates unchanged — the
        engine-outage path (R-122-8/9), never an image fault. Rehearsal step 1 could not trigger
        an over-window refusal inside a batch (a 2.26x crop answered 200), so the isolate is a
        defensive path.
        """
        paths = [Path(p) for p in image_paths]
        out: list[list[float]] = []
        for start in range(0, len(paths), VISUAL_EMBED_GROUP):
            group = paths[start : start + VISUAL_EMBED_GROUP]
            if len(group) == 1:
                out.append(
                    self.embed_visual_image(
                        group[0], dimensions=dimensions, read_timeout_s=read_timeout_s
                    )
                )
                continue
            out.extend(
                self._embed_visual_group(
                    group, dimensions=dimensions, read_timeout_s=read_timeout_s
                )
            )
        return out

    def _embed_visual_group(
        self, group: list[Path], *, dimensions: int | None, read_timeout_s: float | None
    ) -> list[list[float]]:
        """One multi-image body (shape B) for ``group``; isolate to singles on an HTTP status.

        OI-615 / D-300: every image is pre-checked first; an over-ratio image raises its
        ``EmbedInputTooLong`` before ANY body is sent (the caller re-sends the group singly)."""
        model = embed_visual_model(self.config)
        for p in group:
            _visual_precheck(p, model)
        body: dict = {
            "model": model,
            "messages": [
                [
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": _image_data_uri(p)}},
                            {"type": "text", "text": VISUAL_IMAGE_INSTRUCTION},
                        ],
                    }
                ]
                for p in group
            ],
        }
        if dimensions is not None:
            body["dimensions"] = dimensions
        body["cache"] = {"no-cache": True}  # OI-607, on every batched body
        try:
            resp = self._post(
                f"{self._gateway_root}/vllm/embeddings", body, read_timeout_s=read_timeout_s
            )
        except httpx.HTTPStatusError as exc:
            logger.warning(
                "visual embed: %s refused a %d-image body with HTTP %d — isolating to single-image "
                "requests (%s .. %s)",
                model,
                len(group),
                exc.response.status_code,
                group[0].name,
                group[-1].name,
            )
            return [
                self.embed_visual_image(p, dimensions=dimensions, read_timeout_s=read_timeout_s)
                for p in group
            ]
        data = sorted(resp.json()["data"], key=lambda d: d["index"])
        if len(data) != len(group):
            raise LLMError(
                f"{model}: expected {len(group)} visual embeddings, got {len(data)} for a "
                f"{len(group)}-image body ({group[0].name} .. {group[-1].name}) — a fused "
                "multi-image answer is refused, never split"
            )
        return [d["embedding"] for d in data]

    def ocr_page(
        self,
        image_path: Path,
        *,
        prompt: str,
        model: str = "km-ocr",
        max_tokens: int = 8192,  # bare fallback; ocr.py passes km.toml [ocr].max_tokens (now 4096) explicitly
        temperature: float = 0.1,
        repetition_detection: dict | None = None,
        read_timeout_s: float | None = None,
    ) -> OCRResult:
        """Transcribe one page image via a chat-completions VLM.

        Always requests logprobs: ``conf = exp(mean token logprob)`` is the OCR_CONF
        proxy (a chat VLM has no native confidence — D-IMPL-15); None when the serving
        stack returns no logprobs. ``model`` is overridable for the Task-8 dots hybrid
        (``km-ocr-dots``), which is deliberately outside MODEL_NAMES.

        ``repetition_detection`` (vLLM SamplingParams: max/min_pattern_size, min_count)
        is forwarded as a top-level body key so vLLM aborts a degenerate transcription
        loop scheduler-side; the abort surfaces on ``OCRResult.finish_reason`` /
        ``.stop_reason`` (via ``_finish_signals`` — the gateway hides it behind
        finish_reason=="stop"). ``read_timeout_s`` overrides the generating default (the
        alias's gateway timeout + 100 s, R-136-32) for a page that needs its own bound.
        """
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": _image_data_uri(image_path)}},
                    {"type": "text", "text": prompt},
                ],
            }
        ]
        extra_body: dict = {}
        if repetition_detection:
            extra_body["repetition_detection"] = repetition_detection
        # OI-57 (review M6): a deliberate re-OCR after a SERVING-side change (model/flag
        # swap behind the same alias, the OI-137 restart class, a repetition-detection
        # retune) sends a byte-identical body; without a bust the gateway replays the STALE
        # transcription and the re-OCR silently never happened. The within-run escalated
        # retry varies max_tokens so it never replays on its own.
        extra_body["cache"] = {"no-cache": True}
        choice = self._chat(
            messages,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            logprobs=True,
            extra_body=extra_body,
            read_timeout_s=read_timeout_s,
        )
        content = (choice.get("message") or {}).get("content") or ""
        conf: float | None = None
        entries = (choice.get("logprobs") or {}).get("content") or []
        values = [e["logprob"] for e in entries if e.get("logprob") is not None]
        if values:
            conf = math.exp(sum(values) / len(values))
        finish_reason, stop_reason = self._finish_signals(choice)
        return OCRResult(
            markdown=content, conf=conf, finish_reason=finish_reason, stop_reason=stop_reason
        )

    def generate(
        self,
        messages: list[dict],
        *,
        model: str = "km-generate",
        max_tokens: int = 1024,
        temperature: float | None = 0.0,
        extra_body: dict | None = None,
        read_timeout_s: float | None = None,
        max_retry_tokens: int | None = None,
    ) -> str:
        """Chat completion reading ``message.content`` ONLY (never reasoning_content).

        D-IMPL-13 defensive contract: ``finish_reason == 'length'`` with empty content
        is a silently-truncated answer, not a valid empty one — retry ONCE at 2× budget
        (capped at ``max_retry_tokens``), then raise LLMEmptyAnswer. The result is always
        ``strip()``-ed.

        ``extra_body`` merges extra top-level fields into the request body (e.g. the
        LiteLLM cache-control ``{"cache": {"no-cache": True}}`` used by eval tooling).

        ``temperature=None`` sends no temperature at all (a provider that rejects sampling
        parameters); the default stays 0.0.

        Truncation observability (OI-29 class): a ``finish_reason == 'length'`` with
        NON-empty content is a truncated answer that no caller on this path inspects —
        it is indistinguishable from a good one in persisted state — so it is logged at
        WARNING here. ``generate_verbose`` deliberately does NOT warn: it RETURNS the
        signal, and extraction already books it as a truncation_failure and bisects.
        """
        text, finish_reason, _ = self.generate_verbose(
            messages,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            extra_body=extra_body,
            read_timeout_s=read_timeout_s,
            max_retry_tokens=max_retry_tokens,
        )
        if finish_reason == "length" and text:
            # max_tokens as REQUESTED — on the (rare) empty-length retry path the effective
            # budget was the doubled/capped one; the request budget is what an operator
            # would raise, so it is the actionable number.
            logger.warning(
                "%s: response truncated (finish_reason='length') with non-empty content at "
                "max_tokens=%d — the answer is CUT OFF, not complete; raise the caller's "
                "output budget or shorten the prompt (%d chars returned).",
                model,
                max_tokens,
                len(text),
            )
        return text

    def generate_verbose(
        self,
        messages: list[dict],
        *,
        model: str = "km-generate",
        max_tokens: int = 1024,
        temperature: float | None = 0.0,
        extra_body: dict | None = None,
        read_timeout_s: float | None = None,
        max_retry_tokens: int | None = None,
    ) -> tuple[str, str | None, str | None]:
        """Like ``generate`` but also returns the runaway-abort signal.

        Returns ``(text, finish_reason, stop_reason)`` — km-extract needs the abort
        signal to detect a vLLM repetition loop, which the LiteLLM gateway hides behind
        ``finish_reason == "stop"`` (the truth lives in provider_specific_fields; see
        ``_finish_signals``). Same ``_chat`` call path and same D-IMPL-13 empty-``length``
        defense as ``generate`` (retry ONCE at 2× budget, then raise LLMEmptyAnswer);
        ``text`` is ``strip()``-ed. The ``finish_reason``/``stop_reason`` describe the
        FINAL attempt. Unlike ``generate`` this does NOT warn on a truncated non-empty
        answer — the caller gets the signal and acts on it.

        ``max_retry_tokens`` (default None = today's unbounded doubling) caps that retry
        at ``min(max_tokens * 2, max_retry_tokens)``. It exists because the doubling used
        to be *accidentally* safe: at a 49152 window, 24576 → 49152 overflowed the window
        and came back as a contained 400 that extraction BISECTS on. At 65535 the doubling
        FITS over a wide band — a sub-cap budget doubles well inside the window (20000 →
        40000 fits for any prompt under ~25K tokens; even a doubled full 30720 = 61440 fits
        whenever the prompt is ≤ 4095). Where it fits, there is no 400: the request runs for
        ~2× the decode time and returns a gateway 408 — which
        ``extract._is_context_overflow_400`` does not match, so it burns an orchestrator
        attempt instead of bisecting. This module has no knowledge of any model's window,
        so the ceiling can only arrive as a kwarg; extraction passes the request's own budget (the whole
        remaining window since R-144-15, so any doubling would overflow it).

        OI-1168: the re-send is booked as a RETRY of the same call (:class:`_ResendLink`): the first send's
        empty-'length' row is not final and the re-send's rows continue its attempt numbering, so a reader counting
        final rows counts one call. The request bodies, the re-send rule and the return value are unchanged.
        """
        link = _ResendLink()
        token = _RESEND_LINK.set(link)
        try:
            choice = self._chat(
                messages,
                model=model,
                max_tokens=max_tokens,
                temperature=temperature,
                extra_body=extra_body,
                read_timeout_s=read_timeout_s,
            )
            content = (choice.get("message") or {}).get("content") or ""
            if self._is_empty_length(choice):
                retry_tokens = max_tokens * 2
                if max_retry_tokens is not None:
                    retry_tokens = min(retry_tokens, int(max_retry_tokens))
                link.begin_resend()
                choice = self._chat(
                    messages,
                    model=model,
                    max_tokens=retry_tokens,
                    temperature=temperature,
                    extra_body=extra_body,
                    read_timeout_s=read_timeout_s,
                )
                content = (choice.get("message") or {}).get("content") or ""
                if not content.strip():
                    empty = LLMEmptyAnswer(
                        # "retry budget", not "2x budget": max_retry_tokens may have capped
                        # the retry BELOW the double (the reported max_tokens is the truth).
                        f"{model}: empty content after retry at retry budget "
                        f"(finish_reason={choice.get('finish_reason')!r}, "
                        f"max_tokens={retry_tokens})"
                    )
                    empty.finish_reason, empty.stop_reason = self._finish_signals(choice)
                    raise empty
        finally:
            _RESEND_LINK.reset(token)
        finish_reason, stop_reason = self._finish_signals(choice)
        return content.strip(), finish_reason, stop_reason

    def _rerank_tokenizer(self) -> Tokenizer | None:
        """The BGE-M3/XLM-R tokenizer used by the bge-profile rerank input bound, or None.

        Fail-open, but LOUD (once per process, per configured path): ``llm.py`` is in
        every worker's import graph and ``models/`` is gitignored + fetched at setup, so a
        missing artifact must not make rerank unusable — but a bound that quietly stops
        bounding is exactly the silent degradation this project treats as always-a-bug, so
        the reason is logged at WARNING when the lookup is cached. OI-495: the load-and-set
        runs under ``_RERANK_TOKENIZER_LOCK`` (one load per process, not one per thread).
        """
        key = str(((self.config.toml.get("chunk") or {}).get("tokenizer_path")) or "")
        if key in _RERANK_TOKENIZER_CACHE:  # fast path; a dict read is atomic in CPython
            return _RERANK_TOKENIZER_CACHE[key]
        with _RERANK_TOKENIZER_LOCK:
            if key in _RERANK_TOKENIZER_CACHE:
                return _RERANK_TOKENIZER_CACHE[key]
            try:
                tok: Tokenizer | None = get_tokenizer(self.config)
            except Exception as exc:  # noqa: BLE001 — ConfigError, or the tokenizers wheel
                tok = None
                logger.warning(
                    "rerank input bound DISABLED: the BGE-M3 tokenizer is unavailable (%s). "
                    "Over-window query+document pairs will be sent to km-rerank, which may "
                    "silently truncate them and degrade ranking with no signal. Run "
                    "deploy/fetch-models.sh / set [chunk].tokenizer_path.",
                    exc,
                )
            _RERANK_TOKENIZER_CACHE[key] = tok
            return tok

    def _qwen3_rerank_tokenizer(self) -> Tokenizer | None:
        """The pinned Qwen3-Reranker tokenizer (``[rerank].qwen3_tokenizer_path``), or None.

        None is NOT a fail-open: the Qwen3 bound then refuses every pair whose byte bound
        reaches the window (``RerankGuardUnavailable``); under the byte bound no count is needed.
        Loaded once per process under ``_RERANK_TOKENIZER_LOCK`` (OI-495).
        """
        path = tokenizer_path(self.config, TOKENIZER_QWEN3_RERANKER)
        key = _QWEN3_TOKENIZER_KEY + (str(path) if path is not None else "")
        if key in _RERANK_TOKENIZER_CACHE:  # fast path; a dict read is atomic in CPython
            return _RERANK_TOKENIZER_CACHE[key]
        with _RERANK_TOKENIZER_LOCK:
            if key in _RERANK_TOKENIZER_CACHE:
                return _RERANK_TOKENIZER_CACHE[key]
            tok: Tokenizer | None = None
            try:
                if path is None or not path.is_file():
                    raise ConfigError(f"Qwen3-Reranker tokenizer not found at {path}")
                tok = _load_tokenizer_file(path)
            except Exception as exc:  # noqa: BLE001 — ConfigError, or the tokenizers wheel
                logger.warning(
                    "Qwen3 rerank input bound DEGRADED to fail-closed: its tokenizer is "
                    "unavailable (%s). A pair whose UTF-8 bytes reach the window will be REFUSED "
                    "(RerankGuardUnavailable). Run deploy/fetch-models.sh / set "
                    "[rerank].qwen3_tokenizer_path.",
                    exc,
                )
            _RERANK_TOKENIZER_CACHE[key] = tok
            return tok

    def _guard_rerank_inputs(
        self,
        query: str,
        documents: list[str],
        identity: RerankIdentity | None = None,
        wire_query: str | None = None,
        wire_documents: list[str] | None = None,
    ) -> tuple[list[str], list[RerankCut]]:
        """Bound every pair to the window the served reranker can read; return what to SEND.

        PROFILE-AWARE (session 111 lane rr, RR PLAN row 3). ``identity`` is the resolved serve
        (``None`` for the template-skipping INSTRUMENT calls, which keep today's bge bound):

        * **bge** — the raw pair (what bge is sent): raw query + raw document + 4 XLM-R
          specials, counted with BGE-M3, against min(8192 architectural, engine
          ``max_model_len``). ``count_tokens`` returns one sequence's count *including* its 2
          specials, so each side has 2 subtracted before summing (the ``test_chunker.py``
          convention). Tokenizer missing -> bound skipped with a WARNING (unchanged).
        * **Qwen3** — the pair AS SENT (``wire_query`` + ``wire_documents``, i.e. templated),
          against the engine-reported ``max_model_len`` (the SERVE's window; the profile's
          ``fallback_window`` with a WARNING when the engine reports none). Byte bound first:
          UTF-8 bytes >= tokens on every measured pair (RR P4), so a pair whose bytes fit
          needs no count. Past the byte bound the Qwen3 tokenizer counts the concatenated pair
          (RR P4: equal to the engine's count on 56/56) plus the profile's 0 pair specials;
          tokenizer missing there -> ``RerankGuardUnavailable`` (fail-CLOSED: nothing can be
          counted, so nothing can be cut — the call refuses and spends no request).

        Over the window (session 111 lane rrt, owner ruling R-110-11 B — TRUNCATE-AND-RECORD):
        with a resolved ``identity`` the RAW document is cut by the profile's own tokenizer to
        fit (:func:`truncate_rerank_document`; the query and template are never cut), re-wrapped
        and sent, and a :class:`RerankCut` is returned for it. The caller's ``documents`` list is
        never mutated — the cut exists only on the wire. ``RerankInputTooLong`` remains for a
        query that leaves no room for any document, and for the INSTRUMENT path
        (``identity=None``), which keeps rr's raise: an instrument must not silently score a
        different passage than it asked for.

        Returns ``(wire_documents_to_send, cuts)``.
        """
        profile = identity.profile if identity is not None else RERANK_REGISTRY[BGE_RERANKER_ROOT]
        wq = query if wire_query is None else wire_query
        wdocs = list(documents if wire_documents is None else wire_documents)
        cuts: list[RerankCut] = []
        truncate = identity is not None
        if profile.tokenizer == TOKENIZER_BGE_M3:
            window = RERANK_CONTEXT_WINDOW_TOKENS
            if identity is not None and identity.max_model_len:
                window = min(window, identity.max_model_len)
            tokenizer = self._rerank_tokenizer()
            if tokenizer is None:
                return wdocs, cuts
            q_tokens = max(0, count_tokens(query, tokenizer) - 2)
            for i, doc in enumerate(documents):
                d_tokens = max(0, count_tokens(doc, tokenizer) - 2)
                total = q_tokens + d_tokens + RERANK_PAIR_SPECIAL_TOKENS
                if total <= window:
                    continue
                if not truncate:
                    raise RerankInputTooLong(
                        f"rerank pair (query {q_tokens} + document {i} {d_tokens} + "
                        f"{RERANK_PAIR_SPECIAL_TOKENS} specials = {total} tokens) exceeds "
                        f"km-rerank's {window}-token window"
                        + (
                            ", which is architectural (XLM-R max_position_embeddings=8194) "
                            "and cannot be raised"
                            if window == RERANK_CONTEXT_WINDOW_TOKENS
                            else " (the engine-reported max_model_len)"
                        )
                        + ". Shorten the document or lower [chunk].hard_cap_tokens."
                    )
                cut, original, kept, pair = truncate_rerank_document(
                    profile, tokenizer, query, doc, None, window
                )
                wdocs[i] = cut
                cuts.append(RerankCut(i, original, kept, pair, window, profile.tokenizer))
            self._log_rerank_cuts(identity, cuts)
            return wdocs, cuts
        # ------------------------------------------------ Qwen3 profile: the pair AS SENT
        assert identity is not None  # only a resolved identity selects a non-bge profile
        window = identity.max_model_len or profile.fallback_window
        if not identity.max_model_len:
            logger.warning(
                "rerank bound for %s: the engine reports no max_model_len; assuming the "
                "profile's fallback window %d",
                identity.root,
                window,
            )
        tpl = identity.template
        q_bytes = len(wq.encode("utf-8"))
        tokenizer: Tokenizer | None = None
        for i, doc in enumerate(list(wdocs)):
            if q_bytes + len(doc.encode("utf-8")) <= window:
                continue  # bytes >= tokens (RR P4): cannot exceed the window
            if tokenizer is None:
                tokenizer = self._qwen3_rerank_tokenizer()
                if tokenizer is None:
                    raise RerankGuardUnavailable(
                        f"rerank pair (document {i}) reaches {identity.root}'s {window}-token "
                        "window by its byte bound and the Qwen3-Reranker tokenizer is "
                        "unavailable, so it cannot be counted — refused (fail-closed). Run "
                        "deploy/fetch-models.sh / set [rerank].qwen3_tokenizer_path."
                    )
            total = rerank_pair_tokens(profile, tokenizer, wq, doc)
            if total <= window:
                continue
            cut, original, kept, pair = truncate_rerank_document(
                profile, tokenizer, wq, documents[i], tpl, window
            )
            wdocs[i] = tpl.document(cut) if tpl is not None else cut
            cuts.append(RerankCut(i, original, kept, pair, window, profile.tokenizer))
        self._log_rerank_cuts(identity, cuts)
        return wdocs, cuts

    @staticmethod
    def _log_rerank_cuts(identity: RerankIdentity | None, cuts: list[RerankCut]) -> None:
        """One WARNING per call that cut (counts only, never text)."""
        if cuts:
            logger.warning(
                "rerank TRUNCATED %d over-window document(s) for %s (R-110-11 B): %s — each "
                "scored on the part that fits; the full passage is still what is selected, "
                "quoted and cited",
                len(cuts),
                identity.root if identity is not None else "?",
                [(c.index, c.original_tokens, c.kept_tokens, c.window) for c in cuts],
            )

    def rerank_identity(self, model: str = "km-rerank") -> RerankIdentity:
        """Which registered reranker profile serves ``model`` right now — or refuse.

        Reads the STATED weights root (OI-1320: the endpoint -> model record, never an engine host)
        at THIS client's gateway, cached per (alias, gateway) for ``RERANK_IDENTITY_TTL_S`` on a
        positive read and ``RERANK_IDENTITY_NEGATIVE_TTL_S`` on an empty one, with a
        ``RERANK_IDENTITY_TIMEOUT_S`` per-hop timeout. Raises ``RerankIdentityError`` on an
        unread, ambiguous or unregistered identity (logged at WARNING). The point path calls
        this ONCE per ask and hands the result to :meth:`rerank` (``identity=``), so the root it
        records on the trace is the root whose template was applied.
        """
        reader = self._rerank_identity_reader or rerank_identity_reader
        rows = _read_rerank_rows(model, str(self.base_url or ""), str(self.api_key or ""), reader)
        try:
            return resolve_rerank_identity(model, rows)
        except RerankIdentityError as exc:
            logger.warning("%s", exc)
            raise

    def rerank(
        self,
        query: str,
        documents: list[str],
        *,
        model: str = "km-rerank",
        read_timeout_s: float | None = None,
        extra_body: dict | None = None,
        template: str = "auto",
        identity: RerankIdentity | None = None,
        cuts: list[RerankCut] | None = None,
    ) -> list[float]:
        """Cross-encoder relevance scores in INPUT document order.

        POST ``{gateway_root}/rerank`` (D-IMPL-14 — LiteLLM's JinaAI-style rerank
        route at the gateway root, NOT ``/v1/rerank``) with ``{"model", "query",
        "documents"}``. The response ``results[{index, relevance_score}]`` arrives
        sorted by relevance; it is mapped back to input order here. Raises LLMError
        on a length mismatch or missing/duplicate/out-of-range fields, and
        ``RerankInputTooLong`` only when the QUERY leaves no room for a document (or on the
        template-skipping instrument path) — an over-window query+document PAIR on the
        production path is TRUNCATED client-side by the profile's own tokenizer and scored on
        the part that fits (session 111 lane rrt, owner ruling R-110-11 B; see
        ``_guard_rerank_inputs``). Bounding client-side keeps the cut OBSERVABLE: a server
        that silently truncated would leave no record.

        ``cuts`` (lane rrt): when a list is passed, one :class:`RerankCut` per truncated
        document is appended (its ``index`` is the position in ``documents``); the point path
        maps each to its chunk id on the trace (``stages.rerank_model.truncated``) and /ask
        writes the throttled ledger class ``retrieval.rerank_input_truncated``. ``documents``
        itself is never mutated — selection, quoting and citation keep the FULL passage.

        ``read_timeout_s=None`` uses **300 s**, the documented default for the (new)
        ``[retrieval].rerank_read_timeout_s`` key; the config wiring lands with the
        retrieval phase, so today the value is passed by callers or defaulted here. One
        call scores ``fused_top_k`` (50) pairs on a contended host — a whole Spark
        (gpu-node-4) historically, a shared gpu-host GPU since 2026-08-16 — where the 120 s
        client default was a 15x mismatch against an 1800 s gateway, and a client-side
        timeout throws away all prefill already spent.

        ``extra_body`` merges extra top-level fields into the request body under the same
        add-only rule as :meth:`embed_texts` (``model``/``query``/``documents`` are never
        rewritable). ``None`` — every production call site — sends the pre-kwarg body
        unchanged; the eval no-cache wrapper uses it to re-assert the cache buster.

        ``template`` (session 111 lane rr, RR PLAN row 1): ``"auto"`` (default) selects the
        client-side template by the ENGINE-REPORTED root (``identity`` when the caller already
        resolved it — the point path does — else :meth:`rerank_identity`, which REFUSES an
        unread/ambiguous/unregistered root). The bge profile sends the raw pair (byte-identical
        to the pre-registry body); the Qwen3 profile wraps the query and every document in the
        pinned ``qwen3-rr-v1`` template. ``"none"`` skips the template AND the identity read —
        for INSTRUMENTS only (liveness family probes, a serve-not-templating check, bake-offs);
        ``tests/unit/common/test_rerank_template_none_walk.py`` fails on any use under
        ``src/km``. Scores always come back in INPUT order for the caller's documents.
        """
        if template not in ("auto", "none"):
            raise ValueError(f"rerank template={template!r} — must be 'auto' or 'none'")
        if not documents:
            return []
        wire_query, wire_documents = query, documents
        ident: RerankIdentity | None = None
        if template == "auto":
            ident = identity if identity is not None else self.rerank_identity(model)
            if ident.alias != model:
                raise LLMError(
                    f"rerank identity for alias {ident.alias!r} passed to a call on {model!r}"
                )
            tpl = ident.template
            if tpl is not None:
                wire_query = tpl.query(query)
                wire_documents = [tpl.document(d) for d in documents]
        wire_documents, found = self._guard_rerank_inputs(
            query,
            documents,
            identity=ident if template == "auto" else None,
            wire_query=wire_query,
            wire_documents=wire_documents,
        )
        if cuts is not None:
            cuts.extend(found)
        # cache no-cache: the rerank route is live-inference today (verified at the
        # 2026-08-16 bring-up: no cache headers, scores vary at float precision), but
        # LiteLLM's cache supported_call_types CAN include rerank and every other
        # inference path in this client already sends the buster — a future gateway
        # config change reintroducing rerank caching (the exact OI-118/OI-57 history
        # on embeddings) must not silently poison relevance scores.
        body: dict = {
            "model": model,
            "query": wire_query,
            "documents": wire_documents,
            "cache": {"no-cache": True},
        }
        # Add-only merge (see embed's ``_post_embeddings``): routing/payload keys are
        # filtered out; ``extra_body=None`` leaves the body byte-identical, key order included.
        if extra_body:
            body.update(
                {k: v for k, v in extra_body.items() if k not in _RERANK_RESERVED_BODY_KEYS}
            )
        resp = self._post(
            f"{self._gateway_root}/rerank",
            body,
            read_timeout_s=300.0 if read_timeout_s is None else read_timeout_s,
        )
        try:
            payload = resp.json()
        except ValueError as exc:
            # OI-1196: the body by status and shape, never a slice of it (it can echo the query or documents)
            raise LLMError(
                f"{model}: non-JSON rerank response (HTTP {resp.status_code}; body withheld: "
                f"{text_shape(resp.text)})"
            ) from exc
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list) or len(results) != len(documents):
            got = len(results) if isinstance(results, list) else f"<{type(results).__name__}>"
            raise LLMError(f"{model}: expected {len(documents)} rerank results, got {got}")
        scores: list[float | None] = [None] * len(documents)
        for item in results:
            idx = item.get("index") if isinstance(item, dict) else None
            score = item.get("relevance_score") if isinstance(item, dict) else None
            if not isinstance(idx, int) or isinstance(idx, bool) or not 0 <= idx < len(documents):
                raise LLMError(f"{model}: rerank result has bad index {value_shape(idx)}")
            if not isinstance(score, int | float) or isinstance(score, bool):
                raise LLMError(
                    f"{model}: rerank result {value_shape(idx)} has bad relevance_score "
                    f"{value_shape(score)}"
                )
            if scores[idx] is not None:
                raise LLMError(f"{model}: duplicate rerank result index {value_shape(idx)}")
            scores[idx] = float(score)
        # len(results) == len(documents) and indices are unique + in range -> all filled.
        return scores  # type: ignore[return-value]

    def generate_stream(
        self,
        messages: list[dict],
        *,
        model: str = "km-generate",
        max_tokens: int,
        temperature: float,
        on_delta: Callable[[str], None],
        extra_body: dict | None = None,
        max_retry_tokens: int | None = None,
        on_reasoning: Callable[[int], None] | None = None,
    ) -> str:
        """Streaming chat completion over the httpx ``.stream()`` SSE path.

        Sends ``stream: true`` plus LiteLLM's per-request ``cache: {no-cache}``
        (a cached replay would defeat streaming — Wave-3a T2-1 gateway caching).
        Calls ``on_delta`` once per ``choices[0].delta.content`` fragment, verbatim,
        EXCEPT that leading whitespace-only fragments are withheld until the first
        non-whitespace fragment (see ``_consume_sse``); returns the full assembled
        text with the D-IMPL-13 empty-content defense applied to the FINAL text:
        ``finish_reason == 'length'`` with whitespace-only assembled content retries
        ONCE at 2x budget, then raises LLMEmptyAnswer. Because a whitespace-only
        attempt delivers nothing to ``on_delta``, the retry never double-streams.
        The returned text is ``strip()``-ed (delivered fragments are not).

        ``extra_body`` (W8-2 step 4 lane A4, Fable MAJOR-1) merges extra TOP-LEVEL fields into
        the streamed request body under the same OI-68 rule ``_chat`` uses: extra_body goes in
        FIRST and the core keys are written over it, so a key can only ADD to the body and
        never override ``model``/``messages``/``max_tokens``/``temperature``/``stream``/
        ``cache``. Before this the streamed body was hard-coded, so the one call that produces
        every ``/ask`` draft (the surge driver always passes a ``stream_cb``) was the one call a
        per-request serving option could not reach.

        ``max_retry_tokens`` caps the D-IMPL-13 retry at ``min(max_tokens * 2,
        max_retry_tokens)`` — the same semantics as ``generate_verbose``. Default None keeps
        today's unbounded doubling byte for byte. The composer's reasoning lever passes its own
        ``reasoning_max_tokens`` so the retry cannot double an 8192 budget to 16384.

        ``on_reasoning`` (OI-404, session 106): a PROGRESS seam for a reasoning serve, which
        streams nothing on ``delta.content`` until its trace ends. It receives the running COUNT
        of reasoning characters seen in the current attempt — never the trace text, which stays
        out of every return value and every callback (see ``_consume_sse``). Default None keeps
        the call byte-identical to the pre-OI-404 behaviour. A retry re-counts from zero, so
        a caller displaying the count sees it DROP when the D-IMPL-13 empty-``length`` retry starts.

        OI-1168: as in ``generate_verbose``, the re-send is booked as a RETRY of the same call (:class:`_ResendLink`;
        the stream's empty-'length' reading is passed to the booking, which never parses a streamed body).
        """
        link = _ResendLink()
        token = _RESEND_LINK.set(link)
        try:
            text, finish_reason = self._stream_chat(
                messages,
                model=model,
                max_tokens=max_tokens,
                temperature=temperature,
                on_delta=on_delta,
                extra_body=extra_body,
                on_reasoning=on_reasoning,
            )
            if finish_reason == "length" and not text.strip():
                retry_tokens = max_tokens * 2
                if max_retry_tokens is not None:
                    retry_tokens = min(retry_tokens, int(max_retry_tokens))
                link.begin_resend()
                text, finish_reason = self._stream_chat(
                    messages,
                    model=model,
                    max_tokens=retry_tokens,
                    temperature=temperature,
                    on_delta=on_delta,
                    extra_body=extra_body,
                    on_reasoning=on_reasoning,
                )
                if not text.strip():
                    raise LLMEmptyAnswer(
                        # "retry budget", not "2x budget": max_retry_tokens may have capped the
                        # retry BELOW the double (the reported max_tokens is the truth).
                        f"{model}: empty streamed content after retry at retry budget "
                        f"(finish_reason={finish_reason!r}, max_tokens={retry_tokens})"
                    )
        finally:
            _RESEND_LINK.reset(token)
        return text.strip()

    def _stream_chat(
        self,
        messages: list[dict],
        *,
        model: str,
        max_tokens: int,
        temperature: float,
        on_delta: Callable[[str], None],
        extra_body: dict | None = None,
        on_reasoning: Callable[[int], None] | None = None,
    ) -> tuple[str, str | None]:
        """One streaming attempt cycle -> (assembled text, last finish_reason).

        Mirrors ``_post``'s x3 attempts / backoff on 429/5xx/timeouts, but ONLY
        until the first delta is emitted — retrying after fragments reached
        ``on_delta`` would double-stream them to the caller, so mid-stream
        failures re-raise.

        OI-243: in DISPATCHED mode a 429 follows ``_post``'s OI-102 fix class instead of the
        transient ladder — release the ticket, wait the dispatch ladder, re-acquire, bounded
        in total by ``hold_s``, never charged as an attempt. Dark clients are unchanged.

        OI-179: this is the ONE path where TTFT is observable at all, so each attempt records
        BOTH ``ttfb_ms`` (response headers received — the gateway accepted and routed) and
        ``ttft_ms`` (first content fragment DELIVERED to ``on_delta``). The two differ by the
        upstream's prefill, which is the number a per-host concurrency argument (OI-155) needs
        and the one the non-streaming paths structurally cannot supply. ``ttft_ms`` is None for
        a stream that delivered nothing — the whitespace-withholding rule in ``_consume_sse``
        means "no fragment delivered" and "no fragment produced" coincide.
        """
        self.require_ready()
        url = f"{self._openai_base}/chat/completions"
        # OI-68: merge order is LOAD-BEARING, exactly as in ``_chat`` (llm.py:870-890).
        # ``extra_body`` goes in FIRST and the core request keys are written over it, so an
        # extra_body key can only ADD to the body — never override ``model`` (which would
        # misroute past the endpoint arbitration), ``max_tokens``/``temperature`` (which would
        # unpin the caller's budget and determinism), ``stream`` (which would make the SSE
        # parser read a non-stream) or ``cache`` (which would let a cached replay defeat the
        # very streaming this path exists for).
        body: dict = {}
        if extra_body:
            body.update(extra_body)
        body.update(
            {
                "model": model,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "stream": True,
                "cache": {"no-cache": True},
            }
        )
        _render_reasoning(body, model, self.km_generate_thinking_budget, self.reasoning_table)
        headers = {"Authorization": f"Bearer {self.api_key}"}
        attempts = len(self.retry_backoff_s) + 1
        # OI-1323 (c2): the stream twin keeps (1, 2) but sends the logical call id too (job-less recoveries count)
        call_id = uuid.uuid4().hex if self.dispatch_url else None
        emitted = False
        route = self._ledger_route(url)
        first_delta_at: float | None = None
        # R-136-32: the streamed draft (no caller value exists on this path) waits the alias's gateway
        # timeout + 100 (fallback 1900) per read, never DEFAULT_TIMEOUT's 300.
        stream_read_s, stream_anchored = self.generating_default(model)
        stream_timeout = httpx.Timeout(connect=10.0, read=stream_read_s, write=30.0, pool=10.0)

        def guarded_delta(fragment: str) -> None:
            nonlocal emitted, first_delta_at
            if first_delta_at is None:
                first_delta_at = time.monotonic()
            emitted = True
            on_delta(fragment)

        # OI-243: the OI-102 ticketed-429 fix class, on the streaming path — same semantics as
        # ``_post`` (release the slot, dispatch-ladder wait, re-acquire, bounded by ``hold_s``,
        # never charged against the transient ladder). It applies only BEFORE the first delta:
        # a 429 is a whole response, so it can never arrive mid-stream. Dark clients (no
        # ticket) keep the pre-dispatcher ladder byte for byte.
        n429 = 0
        wait_429_s = 0.0
        i = 0
        while i < attempts:
            self._beat_owner()  # plan TIMEOUT row 3a, as in _post (owner thread only, throttled)
            last = i == attempts - 1
            started = time.monotonic()
            first_delta_at = None
            # OI-102: same rule as _post — one ticket per attempt. In observe mode (the
            # retrieval phase, where this path lives) /acquire answers instantly, so the
            # streaming latency this method exists to measure is untouched.
            try:
                ticket = self._acquire_slot(model)
            except Exception:
                self.job_usage.note_acquire_failed()
                raise
            granted = time.monotonic()
            try:
                with self._client.stream(
                    "POST",
                    url,
                    json=body,
                    headers=self._declared_headers(
                        self._call_headers(self._km_call_headers(headers, call_id, i), ticket),
                        ticket,
                        stream_timeout,
                        None,
                    ),
                    timeout=stream_timeout,
                ) as resp:
                    ttfb_ms = (time.monotonic() - started) * 1000.0
                    self._note_endpoint(resp)
                    if resp.status_code == 429 and ticket is not None:
                        delay, spent = self._plan_429_wait(n429, wait_429_s)
                        self._record_attempt(
                            model=model,
                            route=route,
                            outcome=gateway_ledger.classify_status(resp.status_code),
                            attempt=i,
                            attempts_total=attempts,
                            final=spent,
                            started=started,
                            status=resp.status_code,
                            resp=resp,
                            ttfb_ms=ttfb_ms,
                            stream=True,
                            granted=granted,
                            ticket=ticket,
                        )
                        # Drain the (small) 429 body now: it hands the pooled connection back
                        # before the wait below, and — session-31 rule — leaves the terminal
                        # body readable on the error a spent budget raises.
                        resp.read()
                        if spent:
                            resp.raise_for_status()
                        n429 += 1
                        wait_429_s += delay
                        # Give the slot back BEFORE sleeping (see _post); ``_acquire_slot`` at
                        # the top of the loop re-checks ``_aborted`` after the wait.
                        self._yield_slot(ticket)
                        ticket = None
                        self._wait_429(delay)
                        continue  # deliberately WITHOUT ``i += 1`` — a 429 is not an attempt
                    retryable = (resp.status_code == 429 or resp.status_code >= 500) and not last
                    if retryable or resp.status_code >= 400:
                        self._record_attempt(
                            model=model,
                            route=route,
                            outcome=gateway_ledger.classify_status(resp.status_code),
                            attempt=i,
                            attempts_total=attempts,
                            final=not retryable,
                            started=started,
                            status=resp.status_code,
                            resp=resp,
                            ttfb_ms=ttfb_ms,
                            stream=True,
                            granted=granted,
                            ticket=ticket,
                        )
                    if retryable:
                        time.sleep(self.retry_backoff_s[i])
                        i += 1
                        continue
                    if resp.status_code >= 400:
                        # Session-31: READ the body before raising. On a streamed response
                        # httpx leaves it unread, so `exc.response.text` raises ResponseNotRead
                        # and `is_context_overflow_400` — which fails CLOSED on an unreadable
                        # body — returned False for the one error it exists to recognise. /ask
                        # streams its draft, so every overflow-contingent degrade downstream of
                        # a streamed call was dead code. Safe: the response is terminal here.
                        resp.read()
                    resp.raise_for_status()
                    result = self._consume_sse(resp, guarded_delta, on_reasoning=on_reasoning)
                    self._record_attempt(
                        model=model,
                        route=route,
                        outcome=gateway_ledger.classify_status(resp.status_code),
                        attempt=i,
                        attempts_total=attempts,
                        final=True,
                        # OI-1168: generate_stream re-sends exactly this shape (read here: a streamed body is never
                        # parsed by the booking)
                        empty_length=result[1] == "length" and not (result[0] or "").strip(),
                        started=started,
                        status=resp.status_code,
                        resp=resp,
                        ttfb_ms=ttfb_ms,
                        ttft_ms=(
                            None if first_delta_at is None else (first_delta_at - started) * 1000.0
                        ),
                        stream=True,
                        granted=granted,
                        ticket=ticket,
                    )
                    return result
            except httpx.TransportError as exc:
                self._record_attempt(
                    model=model,
                    route=route,
                    outcome=gateway_ledger.classify_exception(exc),
                    attempt=i,
                    attempts_total=attempts,
                    # A mid-stream failure re-raises even when attempts remain (retrying would
                    # double-stream), so `emitted` is part of what makes this attempt final.
                    final=last
                    or emitted
                    or (isinstance(exc, httpx.ReadTimeout) and stream_anchored),
                    started=started,
                    error=gateway_ledger.error_name(exc),
                    ttft_ms=(
                        None if first_delta_at is None else (first_delta_at - started) * 1000.0
                    ),
                    stream=True,
                    granted=granted,
                    ticket=ticket,
                )
                # A ReadTimeout at the gateway-ANCHORED default is final (controller decision; see
                # ``_post``'s anchored_expiry); a fallback-valued one keeps the ladder (r1 MINOR-1).
                anchored_expiry = isinstance(exc, httpx.ReadTimeout) and stream_anchored
                if last or emitted or anchored_expiry:
                    raise
                time.sleep(self.retry_backoff_s[i])
                i += 1
            finally:
                if ticket is not None:
                    self._inflight.remove(ticket)
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _consume_sse(
        resp: httpx.Response,
        on_delta: Callable[[str], None],
        *,
        on_reasoning: Callable[[int], None] | None = None,
    ) -> tuple[str, str | None]:
        """Parse an OpenAI-style SSE chat stream: data: {chunk} lines until [DONE].

        LEADING whitespace-only fragments are withheld from ``on_delta`` until the
        first fragment containing non-whitespace arrives (then flushed in order,
        verbatim). A stream that is ENTIRELY whitespace therefore emits nothing —
        which is what makes the D-IMPL-13 empty-``length`` retry in
        ``generate_stream`` safe: the failed attempt's observed ``"\\n\\n"``
        artifact never reaches the caller, so the retry cannot double-stream.

        ``delta.content`` is the ONLY field read (W8-2 lane A4, pinned by test). A serve
        carrying vLLM's reasoning parser emits the chain of thought as
        ``delta.reasoning_content``; it must never be streamed to a user, never join the
        assembled answer and never be mistaken for content. A frame whose delta carries ONLY
        ``reasoning_content`` contributes nothing here, which is correct: the composer's
        post-checks and the answer row see the answer alone.

        ``on_reasoning`` (OI-404) is told HOW MUCH trace has streamed, never WHAT: per frame that
        carries a non-empty reasoning fragment it receives the running character count of this
        attempt's trace. Both spellings a reasoning parser may put on the wire are counted —
        ``reasoning_content`` (what the non-streamed probe observed on this stack,
        ``eval/reports/session-85/surge/reasoning-probe.json``) and ``reasoning`` (the newer vLLM
        field name) — because which one the gateway forwards on a STREAMED delta has never been
        read (the probe's streamed legs read ``content`` only). A frame carrying both is counted
        once, from ``reasoning_content``. Counting never touches ``parts``, ``pending`` or
        ``on_delta``: the trace can make the UI say "reasoning", it can never become answer text.
        """
        parts: list[str] = []
        pending: list[str] = []  # leading whitespace-only fragments, not yet delivered
        started = False  # True once any non-whitespace fragment was delivered
        finish_reason: str | None = None
        reasoning_chars = 0  # OI-404: a COUNT only; the trace text is never kept
        for line in resp.iter_lines():
            line = line.strip()
            if not line.startswith("data:"):
                continue  # comments (": ping"), event: lines, blank keep-alives
            payload = line[len("data:") :].strip()
            if payload == "[DONE]":
                break
            try:
                chunk = json.loads(payload)
            except ValueError as exc:
                # OI-1196: a streamed /ask frame carries answer text: by shape only, never a slice
                raise LLMError(f"malformed SSE data frame ({text_shape(payload)})") from exc
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            if on_reasoning is not None:
                trace = delta.get("reasoning_content") or delta.get("reasoning")
                if isinstance(trace, str) and trace:
                    reasoning_chars += len(trace)
                    on_reasoning(reasoning_chars)
            fragment = delta.get("content")
            if fragment:
                parts.append(fragment)
                if started:
                    on_delta(fragment)
                elif fragment.strip():
                    started = True
                    for held in pending:
                        on_delta(held)
                    pending.clear()
                    on_delta(fragment)
                else:
                    pending.append(fragment)
            if choices[0].get("finish_reason"):
                finish_reason = choices[0]["finish_reason"]
        return "".join(parts), finish_reason

    # ------------------------------------------------------------------ decide (session 142, lane d3-plumb)

    def decide(
        self,
        state: str | dict[str, Any] | list[Any],
        questions: Mapping[str, DecideQuestion],
        *,
        read_timeout_s: float | None = None,
    ) -> DecideResult:
        """Ask the d3 decision model ``questions`` about ``state`` — ONE typed call through the gateway.

        POST ``{gateway_root}{DECIDE_ROUTE_PATH}`` (the owner's path route, R-142-14 / R-142-15), through the
        dispatcher when one is configured, admitted and booked under the stable name ``km-decide``. The body has
        EXACTLY three keys — ``model`` (the engine's own model name from km.toml ``[decide].engine_model``: the route
        is a pass-through and the engine refuses the stable name), ``state`` and ``questions``. There is NO top-level
        ``instructions`` field and no way to ask for one: the serve answers HTTP 400 to it, so a question's task
        context lives in that question's own ``instructions``. Nothing else rides along (no cache key, no thinking
        switch, no token budget): the engine decodes no tokens and an unknown field is the engine's to refuse.

        A 4xx is NEVER sent again — 400, 404, 408 and 429 alike; a 5xx or a transport failure keeps this client's
        ordinary three attempts. The dispatcher's own 428 ("ticket expired") is re-admitted once as on every route:
        that request never reached the gateway.

        Raises :class:`DecideUnavailable` (the plane did not answer, or the route is not configured or not admitted),
        :class:`DecideRejected` (another 4xx) or :class:`DecideResponseError` (a 200 outside the response contract —
        nothing is repaired). ``ValueError`` is a caller bug (an empty state, no questions, an untyped question).
        A job teardown (``ClientAborted``) propagates unwrapped.

        The identity of the serve is NOT read here and is never inferred from the response: ``echoed_model`` is what
        the response says about itself and proves nothing. A reading brackets its calls with
        :func:`decide_reading`; a product site calls :meth:`decide_or_fallback`, which gates on the pin.
        """
        _check_decide_inputs(state, questions)
        try:
            route = decide_route(self.config)
            self.require_ready()
        except (ConfigError, LLMConfigError) as exc:
            raise DecideUnavailable(
                "not_configured", f"the d3 decision route is not configured: {exc}"
            ) from exc
        body: dict[str, Any] = {
            "model": route.engine_model,
            "state": state,
            "questions": {qid: q.body() for qid, q in questions.items()},
        }
        started = time.monotonic()
        try:
            resp = self._post(
                f"{self._gateway_root}{DECIDE_ROUTE_PATH}",
                body,
                read_timeout_s=read_timeout_s,
                alias=DECIDE_ALIAS,
                retry_429=False,
            )
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            # The message names the status and the route only: an engine's error text can echo parts of a request.
            if status in (408, 429):
                raise DecideUnavailable(
                    f"http_{status}",
                    f"{DECIDE_ALIAS}: HTTP {status} (not sent again)",
                    status=status,
                ) from exc
            if status >= 500:
                raise DecideUnavailable(
                    "http_5xx", f"{DECIDE_ALIAS}: HTTP {status} after every attempt", status=status
                ) from exc
            raise DecideRejected(
                status,
                f"{DECIDE_ALIAS}: HTTP {status} on {DECIDE_ROUTE_PATH} (a 4xx is never sent again)",
            ) from exc
        except httpx.TransportError as exc:
            raise DecideUnavailable(
                "transport", f"{DECIDE_ALIAS}: {type(exc).__name__} after every attempt"
            ) from exc
        except (DispatcherUnavailable, DispatchGroupDown, EngineNotServed) as exc:
            raise DecideUnavailable(
                "admission",
                f"{DECIDE_ALIAS}: not admitted by the dispatcher ({type(exc).__name__})",
            ) from exc
        return _parse_decide_response(resp, questions, wall_s=time.monotonic() - started)

    def decide_or_fallback(
        self,
        state: str | dict[str, Any] | list[Any],
        questions: Mapping[str, DecideQuestion],
        *,
        site: str,
        read_timeout_s: float | None = None,
        on_fallback: Callable[[str], None] | None = None,
    ) -> DecideResult | None:
        """The ONLY way a product site asks d3: the answer, or ``None`` — and on ``None`` the caller runs TODAY'S path.

        SILENT: whatever is wrong with the plane (not configured, not admitted, down, refusing, answering outside
        its contract, or not the pinned serve) this returns ``None`` and raises no :class:`DecideError`.
        NOTIFIES: every such event goes to the degradation ledger as one row of ``llm.decide_unavailable`` (the
        writer throttles per class and severity) with a throttled log WARNING — the admin's notice, rendered on
        ``km status``. NO AUTO-KILL: nothing is switched off; the next call asks again.

        GATED BY THE PIN: the engine's identity (root, engine version, prefix-caching flag) is read through
        :func:`read_decide_identity` — cached per window, so one read serves many calls — and compared with
        km.toml ``[decide.pin]`` BEFORE the call. A serve whose ROOT or a SETTING (``DECIDE_PIN_GATING_FIELDS``) is not
        the pinned one, or whose identity cannot be read, is not asked: a site's threshold is fitted to one model. An
        engine-build difference alone is asked as usual and only logged (report-only, EVAL.34). ``site`` names the
        calling site on the ledger row.

        Not swallowed: ``ValueError`` (a caller bug) and ``ClientAborted`` (a job teardown).
        An offline reading does NOT use this method: it calls :meth:`decide` inside :func:`decide_reading` and lets
        the errors surface.

        ``on_fallback`` (session 143 lane s143-d3rec, additive; default None = unchanged): called with the fallback's
        cause code (a key of :data:`DECIDE_FALLBACK_CAUSES`) after the ledger notice, before ``None`` is returned —
        the d3 recorders' drainer files each row's cause with it. An exception it raises is swallowed (logged by
        type name).
        """
        if not isinstance(site, str) or not site.strip():
            raise ValueError("decide_or_fallback: site must be a non-empty string")
        _check_decide_inputs(state, questions)
        try:
            try:
                decide_route(self.config)
            except ConfigError as exc:
                raise DecideUnavailable(
                    "not_configured", f"the d3 decision route is not configured: {exc}"
                ) from exc
            check_decide_identity(self.config, read_decide_identity(self.config))
            return self.decide(state, questions, read_timeout_s=read_timeout_s)
        except DecideError as exc:
            _note_decide_fallback(site, exc)
            if on_fallback is not None:
                try:
                    on_fallback(_decide_fallback_cause(exc))
                except Exception as failure:  # noqa: BLE001 — the callback never breaks the fallback
                    logger.warning(
                        "decide on_fallback failed (swallowed): %s", type(failure).__name__
                    )
            return None


# ====================================================================================================================
# The d3 decision route (session 142, lane d3-plumb; plan lane F-PLUMB; owner rulings R-142-14 / R-142-15 / R-142-17).
#
# The frozen surface is eval/reports/session-142/lanes/d3-plumb/DECIDE-SIGNATURE.md. In Wave 9 NOTHING in a live path
# calls any of it: d3 only records beside existing decisions in offline readings, and tests/unit/
# test_thinking_default_pin.py holds a census of every ``.decide(`` call in src/km so a new one cannot arrive unseen.
# ====================================================================================================================

#: The three question types the serve answers. ``noul`` is its name for a yes/no question (the answer is P(yes)).
DECIDE_QUESTION_TYPES = ("noul", "choice", "score")

#: The degradation class :meth:`LLMClient.decide_or_fallback` writes (km.common.degradations.registry).
DECIDE_UNAVAILABLE_CLASS = "llm.decide_unavailable"

#: Every ``detail.cause`` the fallback writes, with the severity of its row. ``warn`` = the plane is not answering (it
#: may come back by itself); ``fail`` = something an operator must look at (a request the route refuses, an answer
#: outside the contract, a serve that is not the pinned one). Named in the registry note; pinned by a test.
DECIDE_FALLBACK_CAUSES: dict[str, str] = {
    "not_configured": "warn",
    "admission": "warn",
    "transport": "warn",
    "http_5xx": "warn",
    "http_408": "warn",
    "http_429": "warn",
    "identity_unread": "warn",
    "rejected": "fail",
    "response_contract": "fail",
    "identity_mismatch": "fail",
}

#: A POSITIVE identity read is trusted this long per (source, root) by :func:`read_decide_identity` — the rerank
#: identity reader's window. It bounds the no-restart case: an engine re-served under a running process is seen by
#: the next window, and the fallback then stops asking it.
DECIDE_IDENTITY_TTL_S = 60.0
#: An incomplete read is cached this long, so a dead engine costs one bounded read per window, not one per call.
DECIDE_IDENTITY_NEGATIVE_TTL_S = 10.0
#: Per-request timeout of an identity read (three GETs).
DECIDE_IDENTITY_TIMEOUT_S = 2.0
#: Seconds between two log WARNINGs of the fallback for the same (site, cause). The ledger row has its own throttle.
DECIDE_NOTICE_LOG_INTERVAL_S = 300.0


class DecideError(LLMError):
    """Base of everything :meth:`LLMClient.decide` and the d3 identity check raise on purpose."""


class DecideUnavailable(DecideError):
    """The d3 plane did not answer: not configured, not admitted, a transport failure, a 5xx, a 408 or a 429.

    ``reason`` is one of ``not_configured`` / ``admission`` / ``transport`` / ``http_5xx`` / ``http_408`` /
    ``http_429``; ``status`` is the HTTP status when there was one.
    """

    def __init__(self, reason: str = "transport", message: str = "", *, status: int | None = None):
        super().__init__(message or f"{DECIDE_ALIAS}: unavailable ({reason})")
        self.reason = reason
        self.status = status


class DecideRejected(DecideError):
    """The route answered a 4xx other than 408 / 429 — the request as sent is refused. Never sent again."""

    def __init__(self, status: int = 400, message: str = ""):
        super().__init__(message or f"{DECIDE_ALIAS}: HTTP {status}")
        self.status = status


class DecideResponseError(DecideError):
    """A 200 from the d3 route whose body is outside the response contract. Nothing is repaired."""


class DecideIdentityError(DecideError):
    """The serve behind the d3 route is not the pinned serve.

    ``reason``: ``unread`` (a pinned field could not be read, or no pin is configured), ``mismatch`` (a GATING field
    — root or prefix caching, ``DECIDE_PIN_GATING_FIELDS`` — differs from km.toml ``[decide.pin]``) or ``changed``
    (a gating field at the end of a reading differs from its start, or the end is unread: the reading is void).
    ``fields`` names the pinned fields concerned. An engine-build difference raises none of them (EVAL.34).
    """

    def __init__(self, reason: str = "unread", message: str = "", *, fields: Sequence[str] = ()):
        super().__init__(message or f"{DECIDE_ALIAS}: identity {reason}")
        self.reason = reason
        self.fields = tuple(fields)


@dataclass(frozen=True)
class DecideQuestion:
    """One question of a decide call. Built by :func:`decide_yesno` / :func:`decide_choice` / :func:`decide_score`.

    The serve takes no top-level instructions, so a question's whole task context is its own ``instructions``.
    ``criteria``: ``None`` for a yes/no question; ``{option id: description or None}`` for a choice (at least two,
    in the order the model is to read them); a tuple of ordered level labels for a score (at least two, distinct).
    A wrong shape raises ``ValueError`` here, at construction — never at call time.
    """

    type: str
    instructions: str
    criteria: dict[str, str | None] | tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.type not in DECIDE_QUESTION_TYPES:
            raise ValueError(
                f"question type must be one of {DECIDE_QUESTION_TYPES}, got {self.type!r}"
            )
        if not isinstance(self.instructions, str) or not self.instructions.strip():
            raise ValueError("a question's instructions must be a non-empty string")
        crit = self.criteria
        if self.type == "noul":
            if crit is not None:
                raise ValueError("a yes/no question takes no criteria")
        elif self.type == "choice":
            if not isinstance(crit, dict) or len(crit) < 2:
                raise ValueError("a choice question needs at least two options {id: description}")
            for key, desc in crit.items():
                if not isinstance(key, str) or not key.strip():
                    raise ValueError("a choice option id must be a non-empty string")
                if desc is not None and not isinstance(desc, str):
                    raise ValueError("a choice option's description must be a string or None")
        else:
            if not isinstance(crit, tuple) or len(crit) < 2:
                raise ValueError("a score question needs at least two ordered level labels")
            if any(not isinstance(level, str) or not level.strip() for level in crit):
                raise ValueError("a score level label must be a non-empty string")
            if len(set(crit)) != len(crit):
                raise ValueError("score level labels must be distinct")

    def body(self) -> dict[str, Any]:
        """The wire object, keys in a FIXED order (type, instructions, criteria) and options in the caller's."""
        out: dict[str, Any] = {"type": self.type, "instructions": self.instructions}
        if isinstance(self.criteria, dict):
            out["criteria"] = dict(self.criteria)
        elif isinstance(self.criteria, tuple):
            out["criteria"] = list(self.criteria)
        return out


def decide_yesno(instructions: str) -> DecideQuestion:
    """A yes/no question; its answer is P(yes)."""
    return DecideQuestion(type="noul", instructions=instructions)


def decide_choice(instructions: str, options: Mapping[str, str | None]) -> DecideQuestion:
    """A choice among ``options`` (``{option id: description or None}``, in reading order)."""
    return DecideQuestion(type="choice", instructions=instructions, criteria=dict(options))


def decide_score(instructions: str, levels: Sequence[str]) -> DecideQuestion:
    """A score on ordered ``levels`` (lowest first)."""
    if isinstance(levels, str):
        raise ValueError("score levels must be a sequence of labels, not one string")
    return DecideQuestion(type="score", instructions=instructions, criteria=tuple(levels))


def decide_question_sha256(question: DecideQuestion) -> str:
    """The VERSION STAMP of a question text: the sha256 of exactly what goes on the wire for it.

    Compact JSON of :meth:`DecideQuestion.body` in its own key order, non-ASCII as written. The order of the options
    is part of the stamp because it is part of what the model reads. A site row in km.toml carries this value, so a
    changed wording can never silently keep a threshold fitted to the old one: the row's loader compares it
    (:meth:`km.common.config.DecideSite.for_question`, which computes the stamp with the same function as this one).
    """
    return decide_wire_sha256(question.body())


@dataclass(frozen=True)
class DecideAnswer:
    """One question's answer, with the engine's diagnostics beside it."""

    qid: str
    #: As the ENGINE answered; equals the asked type (anything else is a :class:`DecideResponseError`).
    type: str
    #: ``{label: probability}`` as reported; ``{}`` when the engine reports none.
    probabilities: dict[str, float]
    confidence: float | None
    #: yes/no only: P(yes).
    p_yes: float | None
    #: choice only: the option id the engine names.
    choice: str | None
    #: score only: the expected level.
    score: float | None
    #: Diagnostic — the probability mass that fell on the labels. ``None`` = the engine reported none.
    label_mass: float | None
    #: Diagnostic — whether the raw argmax was a label at all. ``None`` = the engine reported none.
    argmax_is_label: bool | None


@dataclass(frozen=True)
class DecideResult:
    """The typed result of one decide call."""

    #: Exactly the asked question ids, in the asked order.
    answers: dict[str, DecideAnswer]
    input_tokens: int | None
    output_tokens: int | None
    #: The model name the RESPONSE echoes. Informational only — it is NEVER an identity and nothing compares it:
    #: the serve's identity is read by :func:`read_decide_identity` and by nothing else.
    echoed_model: str | None
    #: Client wall seconds of the call, queueing and retries included (latency of record comes from the ledger).
    wall_s: float
    #: The engine's JSON, unmodified.
    raw: dict[str, Any]


def _check_decide_inputs(state: Any, questions: Any) -> None:
    """Caller bugs, refused before anything is sent (``ValueError``)."""
    if isinstance(state, str):
        if not state.strip():
            raise ValueError("decide: state must not be empty")
    elif not isinstance(state, dict | list) or not state:
        raise ValueError("decide: state must be a non-empty string, object or array")
    if not isinstance(questions, Mapping) or not questions:
        raise ValueError(
            "decide: questions must be a non-empty mapping {question id: DecideQuestion}"
        )
    for qid, question in questions.items():
        if not isinstance(qid, str) or not qid.strip():
            raise ValueError("decide: a question id must be a non-empty string")
        if not isinstance(question, DecideQuestion):
            raise ValueError(f"decide: question {qid!r} is not a DecideQuestion")
        # A question is frozen, but a choice's options are a dict a caller can still alter after construction.
        # Validate again here, so that what goes on the wire is always a question that passed the checks.
        question.__post_init__()


def _finite(value: Any) -> TypeGuard[float]:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _parse_decide_response(
    resp: httpx.Response, questions: Mapping[str, DecideQuestion], *, wall_s: float
) -> DecideResult:
    """Validate a 200 against the response contract and type it. Raises :class:`DecideResponseError`; never repairs.

    The messages name question ids and field names only — never a value from the body.
    """

    def bad(what: str) -> DecideResponseError:
        return DecideResponseError(f"{DECIDE_ALIAS}: response outside the contract — {what}")

    try:
        payload = resp.json()
    except ValueError as exc:
        raise bad("the body is not JSON") from exc
    if not isinstance(payload, dict):
        raise bad("the body is not a JSON object")
    answers = payload.get("answers")
    if not isinstance(answers, dict):
        raise bad("no answers object")
    asked, got = set(questions), set(answers)
    if asked != got:
        raise bad(
            f"answers do not match the asked questions (missing {sorted(asked - got)}, "
            f"unasked {len(got - asked)})"
        )
    diagnostics = payload.get("diagnostics")
    if diagnostics is not None and not isinstance(diagnostics, dict):
        raise bad("diagnostics is not an object")
    usage = payload.get("usage")
    if usage is not None and not isinstance(usage, dict):
        raise bad("usage is not an object")

    def tokens(name: str) -> int | None:
        n = usage.get(name) if isinstance(usage, dict) else None
        if n is None:
            return None
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise bad(f"usage.{name} is not a non-negative integer")
        return n

    out: dict[str, DecideAnswer] = {}
    for qid, question in questions.items():
        ans = answers[qid]
        if not isinstance(ans, dict):
            raise bad(f"answer {qid!r} is not an object")
        if ans.get("type") != question.type:
            raise bad(f"answer {qid!r} is not of the asked type {question.type!r}")
        probs = ans.get("probabilities")
        if probs is None:
            probs = {}
        if not isinstance(probs, dict) or not all(
            isinstance(k, str) and _finite(v) for k, v in probs.items()
        ):
            raise bad(f"answer {qid!r}: probabilities is not {{label: number}}")
        confidence = ans.get("confidence")
        if confidence is not None and not _finite(confidence):
            raise bad(f"answer {qid!r}: confidence is not a number")
        p_yes: float | None = None
        choice: str | None = None
        score: float | None = None
        if question.type == "noul":
            value = ans.get("noul")
            if not _finite(value) or not 0.0 <= float(value) <= 1.0:
                raise bad(f"answer {qid!r}: noul is not a probability")
            p_yes = float(value)
        elif question.type == "choice":
            value = ans.get("choice")
            if not isinstance(value, str) or not isinstance(question.criteria, dict):
                raise bad(f"answer {qid!r}: no choice")
            if value not in question.criteria:
                raise bad(f"answer {qid!r}: the choice is not one of the offered options")
            choice = value
        else:
            value = ans.get("score")
            if not _finite(value):
                raise bad(f"answer {qid!r}: score is not a number")
            score = float(value)
        diag = diagnostics.get(qid) if isinstance(diagnostics, dict) else None
        if diag is not None and not isinstance(diag, dict):
            raise bad(f"diagnostics for {qid!r} is not an object")
        label_mass = diag.get("label_mass") if isinstance(diag, dict) else None
        if label_mass is not None and not _finite(label_mass):
            raise bad(f"diagnostics for {qid!r}: label_mass is not a number")
        argmax_is_label = diag.get("argmax_is_label") if isinstance(diag, dict) else None
        if argmax_is_label is not None and not isinstance(argmax_is_label, bool):
            raise bad(f"diagnostics for {qid!r}: argmax_is_label is not a boolean")
        out[qid] = DecideAnswer(
            qid=qid,
            type=question.type,
            probabilities={k: float(v) for k, v in probs.items()},
            confidence=float(confidence) if confidence is not None else None,
            p_yes=p_yes,
            choice=choice,
            score=score,
            label_mass=float(label_mass) if label_mass is not None else None,
            argmax_is_label=argmax_is_label,
        )
    echoed = payload.get("model")
    return DecideResult(
        answers=out,
        input_tokens=tokens("input_tokens"),
        output_tokens=tokens("output_tokens"),
        echoed_model=echoed if isinstance(echoed, str) else None,
        wall_s=wall_s,
        raw=payload,
    )


# ------------------------------------------------------------------ the d3 identity pin


@dataclass(frozen=True)
class DecideIdentity:
    """What the d3 ENGINE reports about itself — read off its model list, its version and its metrics.

    Never built from a decide response. ``None`` in a field means "could not be read"; :meth:`unread` names the
    pinned ones. ``served_id`` and ``max_model_len`` are recorded beside the pin and are not part of it.
    """

    #: ``engine_host`` (owner R-142-17, for now), ``gateway`` (the same reads under the route prefix) or ``stated``
    #: (no read: the owner's statement, :func:`_stated_decide_identity`).
    source: str
    #: The URL root that was read; ``None`` = there was nothing to read from.
    read_from: str | None
    #: The engine's model-list row that carries the configured engine model name.
    served_id: str | None
    #: The WEIGHTS that row reports as its root — never the configured name itself.
    root: str | None
    max_model_len: int | None
    vllm_version: str | None
    #: The ``vllm:cache_config_info`` label, as the text the engine reports (``"False"`` / ``"True"``).
    enable_prefix_caching: str | None
    #: UTC, ISO 8601.
    read_at: str

    def pinned(self) -> dict[str, str | None]:
        """The three :data:`DECIDE_PIN_FIELDS`, in that order."""
        return {name: getattr(self, name) for name in DECIDE_PIN_FIELDS}

    def unread(self) -> tuple[str, ...]:
        """Which pinned fields this read could not fill."""
        return tuple(name for name in DECIDE_PIN_FIELDS if getattr(self, name) is None)


def _decide_gateway_root(config: Config) -> str | None:
    base = (config.llm_base_url or "").rstrip("/")
    if not base:
        return None
    return base[: -len("/v1")] if base.endswith("/v1") else base


def _decide_text_get(url: str, headers: dict[str, str] | None) -> str | None:
    """One GET, body text or None. Never raises (the metrics exposition is not JSON)."""
    try:
        r = httpx.get(url, headers=headers or {}, timeout=DECIDE_IDENTITY_TIMEOUT_S)
        return r.text if r.status_code == 200 else None
    except Exception:  # noqa: BLE001 — unreadable is a recorded absence
        return None


def _read_decide_identity_raw(
    config: Config,
    source: str,
    get: Callable[[str, dict[str, str] | None], Any] | None,
    get_text: Callable[[str, dict[str, str] | None], str | None] | None,
) -> DecideIdentity:
    """THE identity read — one code path for both sources. Never raises.

    The two sources differ ONLY in the URL root and the credential:

    * ``engine_host``: the engine's own ``scheme://host:port`` (the dispatcher's engine row), with the engine's own
      key when ``KM_ENGINE_API_KEY_KM_DECIDE`` is set — never the gateway key. IDENTITY READS ONLY: no decision call
      is ever sent to the engine host (owner R-142-17).
    * ``gateway``: the gateway root plus the route prefix, with the gateway key. Today the gateway forwards none of
      the three paths (they answer 404), so this source reads all-unread until the owner forwards them.
    * ``stated`` (lane s147-stated): NO request at all — :func:`_stated_decide_identity`.

    Three GETs under that root: the model list, the version, the metrics exposition.
    """
    from datetime import UTC, datetime

    from km.common import serving

    if source == "stated":
        return _stated_decide_identity(config)
    read_at = datetime.now(UTC).isoformat()
    root_url: str | None = None
    headers: dict[str, str] | None = None
    engine_model: str | None = None
    try:
        route = decide_route(config)
        engine_model = route.engine_model
        if source == "gateway":
            gateway = _decide_gateway_root(config)
            root_url = f"{gateway}{DECIDE_ROUTE_PREFIX}" if gateway else None
            headers = (
                {"Authorization": f"Bearer {config.llm_api_key}"} if config.llm_api_key else None
            )
        else:
            root_url = route.engine_host
            headers = serving.engine_auth_headers(DECIDE_ALIAS)
            from km.common import modelmap

            if (
                get is None
                and get_text is None
                and not modelmap.host_reads_allowed(config, DECIDE_ALIAS)
            ):
                # OI-1320 (R-147-263; R-147-285 Q1): no engine host is read unless the administrator permits it for
                # km-decide ([models].engine_reads + [models.host_checks]); the identity reads UNREAD (fail-closed:
                # the recorder pauses, decide_or_fallback falls back). The code default source is "stated".
                logger.warning(
                    "decide identity: [decide].identity_source = engine_host but no host check is permitted for %s "
                    '— nothing read; state the model and use identity_source = "stated"',
                    DECIDE_ALIAS,
                )
                root_url = None
    except Exception as exc:  # noqa: BLE001 — an unconfigured route is an unread identity, never a traceback
        logger.warning("decide identity: nothing to read (%s)", type(exc).__name__)
    served_id = weights = version = flag = None
    mml: int | None = None
    if root_url and engine_model:
        fetch = get or (
            lambda url, hdrs: serving.http_get_json(
                url, headers=hdrs, timeout_s=DECIDE_IDENTITY_TIMEOUT_S
            )
        )
        fetch_text = get_text or _decide_text_get
        try:
            body = fetch(root_url + "/v1/models", headers)
            rows = body.get("data") if isinstance(body, dict) else None
            found: set[tuple[str, int]] = set()
            for row in rows or []:
                if not isinstance(row, dict) or row.get("id") != engine_model:
                    continue
                row_root = row.get("root")
                row_len = row.get("max_model_len")
                if isinstance(row_len, bool) or not isinstance(row_len, int) or row_len <= 0:
                    row_len = 0
                if isinstance(row_root, str) and row_root:
                    found.add((row_root, row_len))
            if (
                len(found) == 1
            ):  # exactly one row: two rows under one name are ambiguous, never a guess
                (weights, row_len) = next(iter(found))
                served_id, mml = engine_model, (row_len or None)
        except Exception as exc:  # noqa: BLE001
            logger.warning("decide identity: model list unread (%s)", type(exc).__name__)
        try:
            vbody = fetch(root_url + "/version", headers)
            raw_version = vbody.get("version") if isinstance(vbody, dict) else None
            version = str(raw_version) if raw_version else None
        except Exception as exc:  # noqa: BLE001
            logger.warning("decide identity: version unread (%s)", type(exc).__name__)
        try:
            samples = serving.parse_cache_config_info(fetch_text(root_url + "/metrics", headers))
            values = {s.get("enable_prefix_caching") for s in samples}
            only = values.pop() if len(values) == 1 else None
            flag = only if isinstance(only, str) and only else None
        except Exception as exc:  # noqa: BLE001
            logger.warning("decide identity: metrics unread (%s)", type(exc).__name__)
    return DecideIdentity(
        source=source,
        read_from=root_url,
        served_id=served_id,
        root=weights,
        max_model_len=mml,
        vllm_version=version,
        enable_prefix_caching=flag,
        read_at=read_at,
    )


def _stated_decide_identity(config: Config) -> DecideIdentity:
    """The d3 identity as the OWNER STATES it — no engine, no gateway, no request (owner R-147-263 / R-147-264).

    ``root`` / ``served_id`` / ``max_model_len``: the endpoint -> model record's entry for km-decide
    (:func:`km.common.modelmap.stated`; ``km models state km-decide --model <root> ...``). The two SETTING fields
    (``vllm_version``, ``enable_prefix_caching``) cannot be stated in that record; they are the owner's statement that
    the serving settings did not move (R-147-262: "Other than concurrency, the serving settings remain the same"), so
    they are taken from ``[decide.pin]`` itself. :func:`check_decide_identity` therefore compares the STATED ROOT with
    the pinned root; a settings move is the owner's to state by moving the pin. No entry (or no pin) leaves the fields
    None: an unread identity, which refuses (``decide_or_fallback`` falls back) exactly as an unreadable engine did.
    ``read_from`` names the record's path. Never raises."""
    from datetime import UTC, datetime

    from km.common import modelmap

    read_at = datetime.now(UTC).isoformat()
    try:
        decide_route(config)
    except ConfigError:
        # OI-1320: with the stated source now the CODE DEFAULT, an unconfigured d3 route stays an unread identity
        # (no route, nothing to state), as it was under the engine-host default.
        return _unread_decide_identity("stated")
    try:
        b = modelmap.stated(DECIDE_ALIAS, config=config)
        where = str(modelmap.record_path(config.toml))
    except Exception as exc:  # noqa: BLE001 — a statement that cannot be taken is an unread identity
        logger.warning("decide identity: no statement (%s)", type(exc).__name__)
        return _unread_decide_identity("stated")
    version = flag = None
    if b.model:
        try:
            pin = decide_pin(config)
            version, flag = pin.get("vllm_version"), pin.get("enable_prefix_caching")
        except ConfigError:
            version = flag = None
    return DecideIdentity(
        source="stated",
        read_from=where,
        served_id=b.served_name if b.model else None,
        root=b.model,
        max_model_len=b.max_model_len if b.model else None,
        vllm_version=version,
        enable_prefix_caching=flag,
        read_at=read_at,
    )


def _default_decide_identity_reader(config: Config, source: str) -> DecideIdentity:
    return _read_decide_identity_raw(config, source, None, None)


#: The module-level identity reader ``(config, source) -> DecideIdentity``. A SEAM: tests replace it so that no unit
#: test reads a live plane; production never does.
decide_identity_reader: Callable[[Config, str], DecideIdentity] = _default_decide_identity_reader
#: Clock seam for the TTL tests.
_decide_identity_clock: Callable[[], float] = time.monotonic
_DECIDE_IDENTITY_CACHE: dict[tuple[str, str, str], tuple[float, DecideIdentity]] = {}
_DECIDE_IDENTITY_LOCK = threading.Lock()


def decide_identity_cache_clear() -> None:
    """Drop every cached d3 identity read (tests; a process restart does it too)."""
    with _DECIDE_IDENTITY_LOCK:
        _DECIDE_IDENTITY_CACHE.clear()


def _decide_source(config: Config, source: str | None) -> str:
    if source is not None:
        if source not in DECIDE_IDENTITY_SOURCES:
            raise ValueError(
                f"identity source must be one of {DECIDE_IDENTITY_SOURCES}, got {source!r}"
            )
        return source
    try:
        return decide_route(config).identity_source
    except ConfigError:
        return DECIDE_IDENTITY_SOURCES[0]


def read_decide_identity(
    config: Config,
    *,
    source: str | None = None,
    fresh: bool = False,
    get: Callable[[str, dict[str, str] | None], Any] | None = None,
    get_text: Callable[[str, dict[str, str] | None], str | None] | None = None,
) -> DecideIdentity:
    """The identity of the serve behind the d3 route — ONE function, two sources. Never raises.

    ``source`` is ``engine_host``, ``gateway`` or ``stated`` (no request: the owner's statement, R-147-264);
    ``None`` takes km.toml ``[decide].identity_source`` (code default: ``stated``, OI-1320). An unknown source
    is a caller bug (``ValueError``).

    The result is cached per (source, root read) for :data:`DECIDE_IDENTITY_TTL_S` when complete and
    :data:`DECIDE_IDENTITY_NEGATIVE_TTL_S` when a pinned field is unread. ``fresh=True`` bypasses the cache — an act
    reads the serve it is about to rely on (:func:`check_decide_identity` and :func:`decide_reading` always do).
    ``get(url, headers)`` / ``get_text(url, headers)`` replace the HTTP reads (tests, a record replay); a read given
    either is never cached.

    The identity is what the ENGINE reports. It is never taken from the model name a decide response echoes.
    """
    src = _decide_source(config, source)
    if get is not None or get_text is not None:
        try:
            return _read_decide_identity_raw(config, src, get, get_text)
        except Exception as exc:  # noqa: BLE001 — never raises
            logger.warning("decide identity read failed (unread): %s", type(exc).__name__)
            return _unread_decide_identity(src)
    key = _decide_identity_key(config, src)
    now = _decide_identity_clock()
    if not fresh:
        with _DECIDE_IDENTITY_LOCK:
            hit = _DECIDE_IDENTITY_CACHE.get(key)
            if hit is not None and hit[0] > now:
                return hit[1]
    try:
        ident = decide_identity_reader(config, src)
    except Exception as exc:  # noqa: BLE001 — an identity read never breaks its caller
        logger.warning("decide identity read failed (unread): %s", type(exc).__name__)
        ident = _unread_decide_identity(src)
    ttl = DECIDE_IDENTITY_NEGATIVE_TTL_S if ident.unread() else DECIDE_IDENTITY_TTL_S
    with _DECIDE_IDENTITY_LOCK:
        _DECIDE_IDENTITY_CACHE[key] = (now + ttl, ident)
    return ident


def _decide_identity_key(config: Config, source: str) -> tuple[str, str, str]:
    """The cache key of one identity read: the source, the root it reads and the engine model it looks for —
    what the read DEPENDS on, so two configurations that would read the same thing share one entry."""
    try:
        route = decide_route(config)
    except ConfigError:
        return (source, "", "")
    root = (
        (_decide_gateway_root(config) or "") if source == "gateway" else (route.engine_host or "")
    )
    return (source, root, route.engine_model)


def _unread_decide_identity(source: str) -> DecideIdentity:
    from datetime import UTC, datetime

    return DecideIdentity(
        source=source,
        read_from=None,
        served_id=None,
        root=None,
        max_model_len=None,
        vllm_version=None,
        enable_prefix_caching=None,
        read_at=datetime.now(UTC).isoformat(),
    )


def check_decide_identity(config: Config, identity: DecideIdentity | None = None) -> DecideIdentity:
    """Compare the serve's identity with the pin km.toml ``[decide.pin]``; return it, or raise.

    ``identity=None`` reads it FRESH (never from the cache). Raises :class:`DecideIdentityError`: ``unread`` when ANY
    pinned field could not be read (the build included) or no pin is configured (a missing pin is never a match),
    ``mismatch`` when a GATING field (:data:`DECIDE_PIN_GATING_FIELDS`: root, prefix caching) differs. The message
    names the fields and both values of each — identities, not content.
    An ENGINE-BUILD difference alone (:data:`DECIDE_PIN_BUILD_FIELDS`) is REPORT-ONLY (EVAL.34, owner R-146-32): it
    raises nothing, is logged at INFO through the fallback notice's throttle (:func:`decide_build_note`), and the
    returned identity carries the build it read.
    """
    ident = identity if identity is not None else read_decide_identity(config, fresh=True)
    try:
        pin = decide_pin(config)
    except ConfigError as exc:
        raise DecideIdentityError(
            "unread",
            f"{DECIDE_ALIAS}: no identity pin to compare with ({exc})",
            fields=DECIDE_PIN_FIELDS,
        ) from exc
    unread = ident.unread()
    if unread:
        raise DecideIdentityError(
            "unread",
            f"{DECIDE_ALIAS}: identity unread from {ident.source} ({ident.read_from}): {list(unread)}",
            fields=unread,
        )
    live = ident.pinned()
    changed = [name for name in DECIDE_PIN_GATING_FIELDS if live[name] != pin[name]]
    if changed:
        detail = ", ".join(
            f"{name}: pinned {pin[name]!r}, serving {live[name]!r}" for name in changed
        )
        raise DecideIdentityError(
            "mismatch",
            f"{DECIDE_ALIAS}: the serve is not the pinned serve — {detail}",
            fields=changed,
        )
    note = decide_build_note(pin, ident)
    if note is not None:
        _log_decide_build_note(note, ident)
    return ident


def decide_build_note(pin: Mapping[str, Any], identity: DecideIdentity) -> str | None:
    """The REPORT-ONLY line for an engine-build difference between the pin and a read identity, or None (EVAL.34).

    Pure: no read, no log. None when every :data:`DECIDE_PIN_BUILD_FIELDS` value equals the pin's, or either side
    is unread (an unread field is :func:`check_decide_identity`'s ``unread``, never a note)."""
    live = identity.pinned()
    moved = [
        name
        for name in DECIDE_PIN_BUILD_FIELDS
        if live.get(name) is not None and pin.get(name) is not None and live[name] != pin[name]
    ]
    if not moved:
        return None
    detail = ", ".join(f"{name}: pinned {pin[name]!r}, serving {live[name]!r}" for name in moved)
    return (
        f"{DECIDE_ALIAS}: engine build differs from [decide.pin] — {detail} (report-only, EVAL.34)"
    )


def _log_decide_build_note(note: str, identity: DecideIdentity) -> None:
    """Log the build note at INFO once per :data:`DECIDE_NOTICE_LOG_INTERVAL_S` per serving build (the fallback
    notice's throttle): the cached per-call check of ``decide_or_fallback`` then logs it once per interval. No ledger
    row: nothing is degraded (the results stay trusted, EVAL.34)."""
    key = (
        "engine_build",
        "|".join(str(getattr(identity, n, None)) for n in DECIDE_PIN_BUILD_FIELDS),
    )
    now = time.monotonic()
    with _DECIDE_NOTICE_LOCK:
        last = _DECIDE_NOTICE_LOGGED.get(key)
        due = last is None or now - last >= DECIDE_NOTICE_LOG_INTERVAL_S
        if due:
            _DECIDE_NOTICE_LOGGED[key] = now
    if due:
        logger.info("%s", note)


@dataclass
class DecideReading:
    """The identity bracket of one reading: the serve at its start and at its end."""

    start: DecideIdentity
    end: DecideIdentity | None = None


@contextlib.contextmanager
def decide_reading(config: Config) -> Iterator[DecideReading]:
    """Bracket ONE reading with the identity pin (plan lane F-PLUMB item 5: "around every reading").

    Before the body: the identity is read fresh and must equal the pin (:func:`check_decide_identity` — the body
    does not run otherwise). After the body: it is read fresh again and must equal the start on every GATING field
    (:data:`DECIDE_PIN_GATING_FIELDS`), with NOTHING unread (the build included) — else :class:`DecideIdentityError`
    ``changed``: the model moved under the reading, or the end could not be read, and the reading is VOID. An
    engine-build move alone does not void the reading (EVAL.34; controller ruling D-1408): it is logged and the reading
    STANDS, both ends keeping their build in ``start`` / ``end``. An exception raised by the body is never replaced;
    the end identity is still read and recorded.
    """
    reading = DecideReading(start=check_decide_identity(config))
    try:
        yield reading
    except BaseException:
        reading.end = read_decide_identity(config, fresh=True)
        raise
    reading.end = read_decide_identity(config, fresh=True)
    before, after = reading.start.pinned(), reading.end.pinned()
    moved = [
        name
        for name in DECIDE_PIN_FIELDS
        if after[name] is None or (name in DECIDE_PIN_GATING_FIELDS and after[name] != before[name])
    ]
    if moved:
        detail = ", ".join(f"{name}: {before[name]!r} -> {after[name]!r}" for name in moved)
        raise DecideIdentityError(
            "changed",
            f"{DECIDE_ALIAS}: the serve changed during the reading (VOID) — {detail}",
            fields=moved,
        )
    built = [name for name in DECIDE_PIN_BUILD_FIELDS if after[name] != before[name]]
    if built:
        logger.info(
            "%s: the engine build moved during the reading — %s; the reading STANDS (report-only, EVAL.34)",
            DECIDE_ALIAS,
            ", ".join(f"{name}: {before[name]!r} -> {after[name]!r}" for name in built),
        )


# ------------------------------------------------------------------ the fallback notice

_DECIDE_NOTICE_LOGGED: dict[tuple[str, str], float] = {}
_DECIDE_NOTICE_LOCK = threading.Lock()


def decide_notice_reset() -> None:
    """Forget when each fallback WARNING was last logged (tests)."""
    with _DECIDE_NOTICE_LOCK:
        _DECIDE_NOTICE_LOGGED.clear()


def _decide_fallback_cause(exc: DecideError) -> str:
    if isinstance(exc, DecideUnavailable):
        return exc.reason if exc.reason in DECIDE_FALLBACK_CAUSES else "transport"
    if isinstance(exc, DecideRejected):
        return "rejected"
    if isinstance(exc, DecideIdentityError):
        return "identity_mismatch" if exc.reason == "mismatch" else "identity_unread"
    return "response_contract"


def _note_decide_fallback(site: str, exc: DecideError) -> None:
    """The admin's notice for one fallback: a ledger row and a throttled log WARNING. Never raises.

    Wire-safe by construction (the ledger writer's T10-DA-1): the detail carries the site name, a cause code, an HTTP
    status, the names of pinned fields and the exception's TYPE NAME — never its message, the state, a question or
    a response body.
    """
    try:
        cause = _decide_fallback_cause(exc)
        detail: dict[str, Any] = {
            "site": site,
            "cause": cause,
            "status": getattr(exc, "status", None),
            "fallback": "todays_path",
            **exception_detail(exc),
        }
        if isinstance(exc, DecideIdentityError):
            detail["fields"] = list(exc.fields)
        try:
            record_degradation(
                DECIDE_UNAVAILABLE_CLASS,
                severity=DECIDE_FALLBACK_CAUSES[cause],
                subject_type="endpoint",
                subject_id=DECIDE_ALIAS,
                detail=detail,
            )
        finally:
            now = time.monotonic()
            key = (site, cause)
            with _DECIDE_NOTICE_LOCK:
                last = _DECIDE_NOTICE_LOGGED.get(key)
                due = last is None or now - last >= DECIDE_NOTICE_LOG_INTERVAL_S
                if due:
                    _DECIDE_NOTICE_LOGGED[key] = now
            if due:
                logger.warning(
                    "d3 decision plane unavailable (%s): site %s ran today's path — %s",
                    DECIDE_UNAVAILABLE_CLASS,
                    site,
                    detail,
                )
    except Exception as failure:  # noqa: BLE001 — a notice never breaks the path it describes
        logger.warning("decide fallback notice failed (swallowed): %s", type(failure).__name__)


# ------------------------------------------------------------------ the fan-out width


def decide_width(
    config: Config,
    *,
    requested: int | None = None,
    fetch: Callable[[str], dict | None] | None = None,
) -> WidthReading:
    """The fan-out width of a driver that calls d3 — never above the engine's cap (owner R-142-14: 4 in flight).

    Two readings of the cap, both through the dispatcher and never from an operator flag alone: the RUNNING
    dispatcher's ``/status`` (:func:`km.common.bounded_run.default_width`) and this checkout's dispatcher
    configuration (:func:`km.common.config.decide_engine_cap`). The TIGHTER one is the cap. ``requested`` is honoured
    only up to it (a wider request raises :class:`ConfigError`). With no cap known anywhere — before lane dispatch-d3
    neither reader knows the engine — only one request in flight can be justified.

    WHY THE DRIVER BOUNDS ITSELF: while the retrieval set is served the dispatcher admits without counting, so until
    lane dispatch-d3 is deployed this width is what keeps a run within the cap. ``fetch`` replaces the ``/status``
    read (tests).
    """
    try:
        configured: int | None = decide_engine_cap(config)
    except ConfigError:
        configured = None
    live = default_width([DECIDE_ALIAS], dispatch_url=config.dispatch_url, fetch=fetch, fallback=1)
    reported = live.k if live.source == "dispatch" else None
    known = [c for c in (configured, reported) if c is not None]
    cap = min(known) if known else None
    facts = (
        f"cap {cap} (running dispatcher: {reported}, this checkout's configuration: {configured})"
    )
    if requested is not None:
        if isinstance(requested, bool) or not isinstance(requested, int) or requested < 1:
            raise ConfigError(
                f"decide width: requested width must be a positive integer, got {requested!r}"
            )
        if cap is None and requested > 1:
            raise ConfigError(
                f"decide width: {requested} requested but the engine's cap is unknown ({facts}) — only 1 is possible"
            )
        if cap is not None and requested > cap:
            raise ConfigError(f"decide width: {requested} requested is above the engine's {facts}")
        return WidthReading(
            k=requested,
            source="explicit",
            aliases=(DECIDE_ALIAS,),
            caps={DECIDE_ALIAS: cap} if cap is not None else {},
            dispatch_url=live.dispatch_url,
            note=f"explicit width within the engine's {facts}",
        )
    if cap is None:
        return WidthReading(
            k=1,
            source="fallback",
            aliases=(DECIDE_ALIAS,),
            dispatch_url=live.dispatch_url,
            note=f"the engine's cap is unknown ({facts}; {live.note}) — one request in flight",
        )
    return WidthReading(
        k=cap,
        source="dispatch" if reported is not None and reported == cap else "config",
        aliases=(DECIDE_ALIAS,),
        caps={DECIDE_ALIAS: cap},
        dispatch_url=live.dispatch_url,
        note=f"the engine's {facts}",
    )
