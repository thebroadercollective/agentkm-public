"""km-dispatch: the admission proxy in front of LiteLLM (design Rev 4).

One process, one tally (design §2.7): uvicorn `workers=1` is a correctness requirement.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import os
import socket
import time
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from km.common.config import (
    DECIDE_ALIAS,
    DECIDE_ROUTE_PATH,
    DEFAULT_TOML,
    Config,
    generate_model,
    load_config,
)
from km.common.deadline import (
    CEILING_T_HEADER,
    DEADLINE_KIND_HEADER,
    READ_TIMEOUT_HEADER,
    load_deadline_params,
)
from km.common.serving import (
    MODEL_INFO_PATH,
    alias_timeouts_from_model_info,
    engine_api_key_env,
    engine_auth_headers,
)
from km.common.transient_retry import load_transient_retry, route_transient_window_s
from km.dispatch import arrangement as darr
from km.dispatch import status as dstatus
from km.dispatch.config import load_dispatch, reload_diff
from km.dispatch.episodes import Emit, Tracker, Who, orchestrator_clears
from km.dispatch.forward import WATCH_S, forward_with_watch, stream_with_watch
from km.dispatch.policy import Scheduler, Waiter, parse_owner
from km.dispatch.rates import RateBook, load_frac_mean
from km.dispatch.route_watch import CALL_HEADER, ROUTE_TRANSIENT_HEADER

FORWARD_PATHS = (
    "/v1/chat/completions",
    "/v1/embeddings",
    "/vllm/embeddings",
    "/rerank",
    # Session 142 lane dispatch-d3 (D3-PL-3; owner R-142-14 / R-142-15): the d3 decision route. A gateway PATH
    # pass-through — forwarded to the gateway root + the same path, body untouched.
    DECIDE_ROUTE_PATH,
)
#: A PATH ROUTE belongs to exactly ONE engine, named here by its stable name. On such a path the request body
#: carries the ENGINE'S OWN model name (the gateway forwards the body untouched and the engine refuses the stable
#: name), so the body's `model` can neither identify the engine nor be rewritten to the admitted endpoint: the PATH
#: identifies it. Every other forward path keeps today's rule (the body names a stable alias; the ticketed forward
#: rewrites it to the admitted endpoint).
PATH_ROUTE_ALIAS = {DECIDE_ROUTE_PATH: DECIDE_ALIAS}


def stage_read_timeout_s(toml: dict | None) -> float:
    """The forward's read timeout = the gateway mirror + 100 (plan TIMEOUT row 3d, R-122-29).

    It must be >= every client timeout, and the client ceiling IS gateway + 100, so both follow the
    ONE mirror ``[extraction].gateway_timeout_s`` (3800 s at the R-124-3 mirror of 3700; it was
    1900 s at 1800, the old literal's value byte for byte); derived at start-up, so a mirror
    change needs a restart.
    """
    return load_deadline_params(toml).client_ceiling_s


#: Consecutive failed forwards to ONE engine before it is taken out of rotation. Three, not
#: one: a single 5xx is a bad request or a model-side refusal, and taking an engine down on
#: it would halve the plane's capacity over noise. Any success resets the run.
DOWN_AFTER_CONSECUTIVE = 3
#: How often a down engine gets a gateway trial request (TRIAL_CAPABILITIES; OI-1320: never an engine-host read).
#: Cheap, and the only way back into rotation short of a restart.
DOWN_PROBE_EVERY_S = 10.0
#: The alert queue is drained into `km.audit_log` by the housekeeper. It is capped so a long
#: Postgres outage cannot grow it without bound; every alert is ALSO logged at WARNING when
#: it is raised, so a dropped one is still discoverable in the journal.
MAX_PENDING_ALERTS = 200
#: The bound of the (test-seam) engine-seqs read at start-up; no engine host is read (OI-1320).
PROBE_TIMEOUT_S = 5.0
#: Plan TIMEOUT row 4f: the start-up gateway-setting read's bound (km.common.serving's 8 s).
GATEWAY_READ_S = 8.0
#: OI-618: the gateway-setting read is RE-READ this often by the housekeeper (admit mode only), so an
#: ``unreadable`` start-up read (a gateway briefly down) clears at the next readable ``agree`` instead of standing
#: until a restart, and a later gateway change is seen. One bounded GET /model/info — no engine, no inference.
#: ``app.state.gateway_reread_s`` is the seam; 0 disables the re-read (the pre-OI-618 start-up-only behaviour).
GATEWAY_REREAD_S = 300.0
#: Capabilities that carry no generation budget, so no derived deadline and no gateway compare.
_NON_GENERATING = frozenset({"embed_text", "embed_visual", "rerank", "decide"})
#: R-147-263 (lane s147-stated): a DOWN engine with NO ``[hosts.urls]`` row — reached only through the gateway, e.g. an
#: engine behind a tunnel this host cannot reach (R-147-261) — comes back by ONE TRIAL REQUEST THROUGH THE GATEWAY in
#: its capability's own shape (PLANE.26: chat with thinking stated off, PLANE.16; km-decide on its path route), at most
#: one in flight per engine, every DOWN_PROBE_EVERY_S, never awaited by the housekeeper. Any 2xx restores it (the same
#: "any success resets the run" rule that downs it). The same-engine (weights) check of an URL engine's recovery is
#: NOT made: that check is an engine read, and the model is the owner's statement (R-147-264). km-verify (an external
#: route, R-138-13) and every other url-less capability keep the old rule: only a restart clears them.
TRIAL_CAPABILITIES = frozenset(
    {
        "extract",
        "generate",
        "adjudicate",
        "decide",
        # OI-1320: every engine recovers by a gateway trial now (no [hosts.urls] /v1/models probe); the shapes are
        # PLANE.26's (scripts/ops/probe_endpoints.py ROUTES), text-only and corpus-free.
        "ocr",
        "ocr_dots",
        "embed_text",
        "embed_visual",
        "rerank",
    }
)
#: The embed / rerank trials' fixed, corpus-free input.
TRIAL_TEXT = "OK"
#: One trial's bound (a few output tokens on an idle engine; never awaited by the housekeeper).
TRIAL_TIMEOUT_S = 60.0
#: The trial's chat prompt and token bound (no corpus text: a fixed instruction).
TRIAL_PROMPT = "Reply with the single word OK."
TRIAL_MAX_TOKENS = 16
#: The d3 trial: a fixed known-yes question (scripts/ops/probe_endpoints.py's own), the wire form of a ``noul``.
TRIAL_DECIDE_STATE = "A bolt of steel and a nut of brass."
TRIAL_DECIDE_QUESTION = "Is the bolt made of steel?"


def trial_request(spec: Any, toml: Mapping[str, Any] | None) -> tuple[str, dict[str, Any]] | None:
    """``(gateway path, JSON body)`` of the recovery trial for a down engine (OI-1320: every engine), or None (no trial for its capability,
    or an unconfigured d3 route). Pure apart from reading km.toml through the decide-route reader."""
    capability = getattr(spec, "capability", None)
    if capability not in TRIAL_CAPABILITIES:
        return None
    if capability == "decide":
        from km.common.config import ConfigError, decide_route

        try:
            model = decide_route(dict(toml or {})).engine_model
        except (ConfigError, ValueError):
            return None
        return DECIDE_ROUTE_PATH, {
            "model": model,
            "state": TRIAL_DECIDE_STATE,
            "questions": {"q": {"type": "noul", "instructions": TRIAL_DECIDE_QUESTION}},
        }
    name = str(spec.name)
    if capability in ("embed_text", "embed_visual"):
        # PLANE.26's text arm for both embed families (POST /v1/embeddings; the visual engine takes text queries).
        return "/v1/embeddings", {"model": name, "input": [TRIAL_TEXT], "cache": {"no-cache": True}}
    if capability == "rerank":
        # PLANE.26: the gateway-root JinaAI-style rerank route (llm.py rerank, D-IMPL-14).
        return "/rerank", {
            "model": name,
            "query": TRIAL_TEXT,
            "documents": [TRIAL_TEXT],
            "cache": {"no-cache": True},
        }
    from km.common.reasoning import intent_fragment, load_reasoning_table
    from km.common.reasoning import render as render_reasoning

    body: dict[str, Any] = {
        "model": name,
        "messages": [{"role": "user", "content": TRIAL_PROMPT}],
        "max_tokens": TRIAL_MAX_TOKENS,
        "temperature": 0.0,
        "cache": {"no-cache": True},  # OI-57: a cached answer is no evidence the engine is back
        **intent_fragment(False),
    }
    render_reasoning(body, name, budget=None, table=load_reasoning_table(toml))
    return "/v1/chat/completions", body


#: Back-off after a failed audit mirror, so a Postgres outage cannot turn the 1 s housekeeper
#: into a 1 s reconnect storm.
SNAPSHOT_BACKOFF_S = 60.0
#: Plan OUTAGE Row 3 (a): the start-up seed read of the open alert keys (one bounded, index-backed read) — best-effort,
#: bounded, never blocks start-up.
SEED_READ_S = 10.0
#: Plan OUTAGE Row 3 (c): the response headers the client's classifier reads (km.orchestrator.outage's
#: FORWARD_ERROR_HEADER / ENGINE_STATE_HEADER, lower-cased there; pinned equal by tests/unit/dispatch/test_episodes.py).
#: The request headers the client declares its deadline in live in km.common.deadline beside CEILING_T_HEADER.
ENGINE_STATE_HEADER = "X-KM-Engine-State"
FORWARD_ERROR_HEADER = "X-KM-Forward-Error"
#: R-135-7 (owner, session 135): TCP keepalive on every upstream socket. A NON-streamed generation sends no
#: byte back until it is done, so its connection sits idle for minutes; on the direct (NATed) RunPod path an
#: idle-connection drop lost finished responses with no RST at ~375 s (eval/reports/session-134/w9-reingest/
#: INCIDENTS.md, session-135 entries). A probe after every 60 s of idle keeps the path's state warm (an ANSWERED
#: probe re-arms the 60 s idle timer; the 30 s interval applies only between UNANSWERED probes), and 5 unanswered
#: probes (60 + 5 x 30 ~ 210 s) end a dead connection. Linux only probes sockets that opt in (the host default
#: tcp_keepalive_time is 7200 s), so this is per socket, not a sysctl. Fable r1 NOTE: an explicit transport does
#: not mount env-var proxies (HTTP(S)_PROXY) — inert here, the km-dispatch unit sets none.
UPSTREAM_SOCKET_OPTIONS: tuple[tuple[int, int, int], ...] = (
    (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
    (socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 60),
    (socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 30),
    (socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 5),
)
log = logging.getLogger(__name__)


def make_upstream_client() -> httpx.AsyncClient:
    """The forwarding client: httpx defaults (http/1.1, no retries, default limits) + TCP keepalive."""
    return httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(socket_options=list(UPSTREAM_SOCKET_OPTIONS))
    )


def effective_down_quiet_s(configured: float, ladder: Any) -> tuple[float, dict | None]:
    """Review r1 m4: ``(the DOWN quiet clock in force, None | the refusal's facts)``. The configured value stands only
    while the job-bound ladder is ON and its SHORTEST span, (1 - jitter) x sum(backoff_s), is at least it; otherwise
    the old rule (0) stands and the facts say why."""
    if configured <= 0:
        return 0.0, None
    span = (
        (1.0 - float(ladder.jitter_frac)) * float(sum(ladder.backoff_s)) if ladder.enabled else 0.0
    )
    if ladder.enabled and span >= configured:
        return float(configured), None
    return 0.0, {
        "configured_down_quiet_s": float(configured),
        "ladder_enabled": bool(ladder.enabled),
        "ladder_shortest_span_s": round(span, 3),
        "why": (
            f"[dispatch].down_quiet_s {configured:g} s is not covered by the job-bound transient ladder "
            f"({'off' if not ladder.enabled else f'shortest span {span:g} s'}): a dead engine's early finals would be "
            "charged, so the old DOWN rule (3 consecutive failures) stands — raise the ladder or lower down_quiet_s"
        ),
    }


def outcome_kind(
    status_code: int, reason: str, *, forward_s: float | None, declared_s: float | None
) -> str | None:
    """A forward's outcome KIND for the tracker (km.dispatch.episodes), or None when it is no evidence either way.

    A 499 'disconnect' is a CLIENT TIMEOUT only when its duration + the watch granularity reached the read timeout the
    client DECLARED (a match against the client's own threshold, never a time-window guess); a plain disconnect (a
    worker killed, an abort) and a /release 'cancelled' stay uncounted. A 408 (the gateway's own timeout) now counts
    toward DOWN like a 5xx; before plan OUTAGE Row 3 it RESET the run, so a hung engine was never downed.
    """
    if reason == "cancelled":
        return None
    if reason == "disconnect":
        if declared_s is not None and forward_s is not None and forward_s + WATCH_S >= declared_s:
            return "client_timeout"
        return None
    if reason == "error":
        return "error"
    if status_code >= 500:
        return "5xx"
    if status_code == 408:
        return "408"
    if 200 <= status_code < 300:
        return "ok"
    return "other"


def _float_header(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and out >= 0 else None  # NaN / negative -> not declared


def _read_arrangement(cfg: Config) -> tuple[darr.Arrangement | None, dict]:
    """``(record or None, {"path", "state": ok|missing|malformed, "error"})`` — never raises (post-ING-1 (A))."""
    try:
        path = darr.arrangement_path(cfg.toml)
    except darr.ArrangementError as exc:
        return None, {"path": None, "state": "malformed", "error": str(exc)}
    try:
        arr = darr.load_arrangement(path)
    except darr.ArrangementError as exc:
        return None, {"path": str(path), "state": "malformed", "error": str(exc)}
    return arr, {"path": str(path), "state": "ok" if arr is not None else "missing", "error": None}


def _live_toml_text() -> str | None:
    """The km.toml the services load (``KM_TOML`` or the repo default), as text — for the switch ledger only."""
    try:
        return Path(os.environ.get("KM_TOML") or DEFAULT_TOML).read_text(encoding="utf-8")
    except OSError:
        return None


def app_factory(
    cfg: Config | None = None, *, upstream: str | None = None, clock=time.monotonic
) -> FastAPI:
    cfg = cfg or load_config()
    # Post-ING-1 (A): the serve-arrangement record. A MALFORMED record never stops the dispatcher (Restart=always would
    # make it a new single point of failure): it starts on the km.toml fallback and raises DISPATCH_CAP_FALLBACK.
    arr, arr_state = _read_arrangement(cfg)
    dc = load_dispatch(cfg, arrangement=arr)
    sched = Scheduler(dc, clock=clock)
    # Plan TIMEOUT row 1: the per-engine FULL-LOAD decode-rate book. Telemetry — fed, and carried
    # on every admit-mode grant, whatever `[llm.deadline].enabled` says (only the CLIENT's
    # derivation is lever-gated). Exempt engines (the embedders) are never sampled.
    deadline_params = load_deadline_params(cfg.toml)
    forward_timeout_s = stage_read_timeout_s(cfg.toml)
    rates = RateBook(
        deadline_params,
        exempt=frozenset(n for n, spec in dc.engines.items() if spec.exempt),
    )
    wids = itertools.count(1)
    cond = asyncio.Condition()
    # Plan OUTAGE Row 3 (a)/(b)/(e): failure runs, DOWN marks, outage episodes, the timeout-configuration detector and
    # the R-122-32 suspect — pure state, fed below, its rows written by the audit mirror.
    # Review r1 m4: the DOWN quiet clock is safe only while a job-bound call keeps failing for LONGER than it (a dead
    # engine's finals then land after the mark and re-queue FREE). Its shortest span is (1 - jitter) x sum(backoff_s);
    # with the ladder off, or a span below down_quiet_s, a dead engine's early finals would read "up" and be CHARGED
    # (R-122-8). So the old rule (0) stands then, with one loud alert.
    ladder = load_transient_retry(cfg.toml, strict=False)
    down_quiet_s, quiet_refused = effective_down_quiet_s(dc.down_quiet_s, ladder)
    tracker = Tracker(
        down_after=DOWN_AFTER_CONSECUTIVE,
        quiet_close_s=DOWN_PROBE_EVERY_S,
        clock=clock,
        on_emit=lambda e: log.warning("dispatch %s: %s", e.action, e.ref),
        max_pending=MAX_PENDING_ALERTS,
        # OI-1323 (c1): the DOWN rule's quiet clock ([dispatch].down_quiet_s; 0 = today's rule).
        down_quiet_s=down_quiet_s,
        # OI-1323 (c2): W_t, derived from the SAME [llm.transient_retry] table the workers' ladder reads.
        transient_window_s=route_transient_window_s(ladder),
    )
    if quiet_refused is not None:
        log.error("dispatch: %s", quiet_refused["why"])
        tracker.config_alert("down_quiet", "down_quiet_above_ladder_span", quiet_refused)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not hasattr(app.state, "upstream_client"):
            app.state.upstream_client = make_upstream_client()
        await _seed_open_alerts()
        try:
            await _identity_check()
        except Exception:  # noqa: BLE001 — a failed probe must never block start-up
            log.exception("dispatch: start-up identity check failed; placement left as-is")
        try:
            await _cap_check("start")
        except Exception:  # noqa: BLE001 — the cap read must never block start-up
            log.exception("dispatch: start-up cap check failed; caps stay record/km.toml")
        app.state.housekeeper = asyncio.create_task(_housekeep(app))
        # Plan TIMEOUT row 4f: the gateway-setting read runs as its OWN task — never awaited at
        # start-up, so /acquire is served while it runs (the read is bounded at 8 s anyway).
        app.state.gateway_check = asyncio.create_task(_gateway_timeout_check())
        app.state.gateway_read_at = clock()
        try:
            yield
        finally:
            app.state.housekeeper.cancel()
            app.state.gateway_check.cancel()
            for trial in list(app.state.trials.values()):
                trial.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await app.state.gateway_check
            await app.state.upstream_client.aclose()

    app = FastAPI(
        title="km-dispatch", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.cfg = cfg
    app.state.sched = sched
    app.state.dc = dc
    app.state.cond = cond
    app.state.rates = rates
    app.state.tracker = tracker
    app.state.forward_timeout_s = forward_timeout_s
    # Plan TIMEOUT row 4f: the mirror vs the gateway's real per-alias SETTING, filled by the
    # start-up read below; rendered on /status as "gateway_timeout".
    app.state.gateway_timeout = {
        "mirror": deadline_params.gateway_s,
        "served_by_alias": None,
        "agree": None,
        "state": "pending",
        "reads": 0,
        "read_at": None,
    }
    app.state.gateway_reread_s = GATEWAY_REREAD_S
    app.state.gateway_read_at = clock()
    app.state.upstream = (upstream or _gateway_root(cfg.llm_base_url or "")).rstrip("/")
    app.state.poll_s = dc.poll_s
    app.state.up_since = time.time()
    app.state.observed = {}
    app.state.waiter_map = {}  # client wid -> scheduler wid
    app.state.admitted = {}  # client wid -> admission payload not yet fetched
    app.state.forwards = {}  # ticket -> asyncio.Event (set by /release to cancel)
    app.state.engine_identity = {}
    # OI-244 residuals (W8-6, owner ruling 30) — what `km status` needs to tell a PINNED plane
    # from a healthy one without a DB read. `placement_configured` is THIS process's load-time
    # `[dispatch].placement` (not whatever km.toml says now: a later edit without a restart must
    # not read as a pin). `identity_mismatches` counts every DISPATCH_ENGINE_MISMATCH this process
    # raised, start-up or recovery — it is recorded even when `_pin_to_affinity()` is a no-op
    # (configured affinity), because the engine DID come back on other weights. Process-lifetime
    # by design: only the admin, via a restart, rules the contamination window closed.
    app.state.placement_configured = dc.placement
    app.state.identity_mismatches = []  # [{"engine", "drift", "at"}]
    # OI-244 residual (i): engines that answered `/v1/models` with no identifiable weights and
    # were kept down for it — one DISPATCH_ENGINE_UNIDENTIFIED per down episode, cleared on
    # restore.
    app.state.unidentified = set()
    # --- housekeeping (Task 5) ---------------------------------------------------------
    app.state.tick_s = 1.0  # housekeeper cadence (test seam, like app.state.poll_s)
    app.state.snapshot_every_s = dstatus.SNAPSHOT_EVERY_S
    app.state.probe_every_s = DOWN_PROBE_EVERY_S
    app.state.engine_fail = (
        tracker.fail
    )  # engine -> consecutive counted failures (the tracker's dict)
    app.state.down = tracker.down  # engines THIS process has marked down (the tracker's set)
    app.state.trials = {}  # url-less engine -> its in-flight recovery trial task (R-147-263)
    app.state.stalled_alerted = set()  # engines already alerted for the current stall
    app.state.pending_alerts = []  # [(kind, ref)] awaiting the audit mirror
    app.state.last_snapshot_at = clock()  # first mirror one full interval in (never at boot)
    app.state.last_probe_at = clock()
    app.state.audit_retry_at = 0.0
    # --- OI-590 / R-122-19: hot reload (POST /reload) -------------------------------------------
    #: the config reader a reload uses (test seam): a FRESH read of km.toml + /etc/km/env each call.
    app.state.reload_config = load_config
    app.state.reloads = []  # [{"at", "applied", "refused"}] — process-lifetime, rendered on /status
    # --- post-ING-1 (A), owner R-142-98 / R-136-89 (OI-767 first half): caps follow the STATED serve -----------------
    app.state.arrangement = arr
    app.state.arrangement_state = arr_state
    app.state.cap_cfg = cfg  # the configuration the caps were last resolved from (start-up, then each applied reload)
    #: alias -> the engine-reported max_num_seqs (D-51 A-1: it wins over the record). Empty while no serve exposes it.
    app.state.engine_seqs = {}
    #: alias -> this process's /v1/models read of EVERY seq-capped engine — used for ``cap_stale`` ONLY (REREVIEW m3:
    #: never the extract-only ``engine_identity`` map, whose cross-engine fingerprint check would pin affinity on an
    #: OCR/generate engine that serves different weights by design).
    app.state.cap_identity = {}
    app.state.cap_alerted = set()  # (kind, alias, key) — one alert per stale record / disagreement
    app.state.arrangement_unrestated = []  # seq-capped aliases with no statement since the last phase switch

    def _drain() -> None:
        for adm in sched.step():
            cwid = next((k for k, v in app.state.waiter_map.items() if v == adm.wid), None)
            if cwid is None:
                # Should never happen (every scheduler wid in waiter_map has a client wid) —
                # belt-and-braces: don't crash the drain loop over one bad admission, and don't
                # strand the slot forever either (release it back rather than let it dangle
                # unpresented for a full ticket_ttl_s).
                log.error(
                    "drain: admission for wid=%s has no client waiter; releasing ticket", adm.wid
                )
                sched.release(adm.ticket)
                continue
            app.state.admitted[cwid] = {
                "admitted": True,
                "ticket": adm.ticket,
                "endpoint": adm.endpoint,
                "exempt": adm.exempt,
                # Plan TIMEOUT row 1c: the placed engine's full-load rate, read at the grant.
                "rate": rates.quantile(adm.endpoint, clock()),
            }
            del app.state.waiter_map[cwid]

    def _pop_admitted(cwid: str) -> dict | None:
        adm = app.state.admitted.pop(cwid, None)
        if adm is not None and not sched.has_ticket(adm["ticket"]):
            return None  # expired before it was fetched (M5 ii): re-enqueue below
        return adm

    def _raise_alert(kind: str, ref: dict) -> None:
        """Queue one alert for the audit mirror, and log it NOW.

        The log line is the guarantee: the mirror can be unavailable (Postgres down, no DSN
        configured at all), and an alert that exists only in a queue nobody can read would be
        exactly the silent degradation this machinery exists to surface.
        """
        log.warning("dispatch alert %s: %s", kind, ref)
        q = app.state.pending_alerts
        while len(q) >= MAX_PENDING_ALERTS:
            log.error("dispatch alert queue full — dropping the oldest (%s)", q.pop(0)[0])
        q.append((kind, ref))

    def _note_forward_result(
        endpoint: str | None,
        status_code: int,
        reason: str,
        *,
        forward_s: float | None = None,
        declared_s: float | None = None,
        who: Who | None = None,
        issued_at: float | None = None,
        facts: dict | None = None,
        call: str | None = None,
        observed: bool = False,
    ) -> None:
        """Down detection: >= DOWN_AFTER_CONSECUTIVE forwards to one engine ending in an upstream error, a 5xx, a
        declared client timeout or a 408 take it out of rotation (plan OUTAGE Row 3 (b): before it, timeouts could
        never down a HUNG engine).

        A plain 499 (client disconnect / `/release` cancel) is NOT evidence either way — it neither counts against
        the engine nor resets a failing run. There is no `await` between the read and the write below, so in this
        single-task event loop the counter update and the `mark_down` are atomic with respect to other forwards.
        """
        if not endpoint or endpoint not in dc.engines:
            return
        kind = outcome_kind(status_code, reason, forward_s=forward_s, declared_s=declared_s)
        if kind is None:
            return
        if observed:  # OI-1353: observe mode alerts and does nothing else
            tracker.observe(endpoint, kind, call=call, issued_at=issued_at, forward_s=forward_s)
            return
        if tracker.note(
            endpoint,
            kind,
            who,
            issued_at=issued_at,
            facts=facts,
            call=call,
            forward_s=forward_s,
        ):
            _mark_engine_down(endpoint, status_code, reason)

    def _mark_engine_down(endpoint: str, status_code: int | None, reason: str | None) -> None:
        """Take ``endpoint`` out of rotation: DISPATCH_ENGINE_DOWN + the tracker's episode (unchanged since Row 3)."""
        sched.mark_down(endpoint, True)
        ref = {
            **dstatus.alert_ref(sched.snapshot(), endpoint),
            "consecutive_failures": tracker.fail.get(endpoint, 0),
            "last_status": status_code,
            "last_reason": reason,
        }
        _raise_alert("DISPATCH_ENGINE_DOWN", ref)
        tracker.mark(endpoint, ref)

    app.state.note_forward_result = _note_forward_result

    def _stated_identity(name: str) -> dict | None:
        """The engine's identity as the OWNER STATES it (OI-1320; owner R-147-263 / R-147-264) — the endpoint -> model
        record's entry (``km.common.modelmap.stated``), in the shape the cross-engine and ``cap_stale`` checks compare:
        ``{"served": [served name], "weights": [root], "max_model_len": int | None, "at", "source": "stated"}``
        (:func:`darr.stated_cap_identity`; ``at`` = when it was stated, read by the cap verdict); None when
        nothing is stated. NO engine host is contacted (the former ``GET <[hosts.urls]>/v1/models`` read is gone: a
        host this machine cannot reach is a normal serve, R-147-263). Never raises; no I/O beyond the record's stat."""
        return darr.stated_cap_identity(name, cfg)

    def _fingerprint(ident: dict) -> tuple:
        """What "the same engine" MEANS: the same weights at the same window.

        NOT the served alias. Every engine on this infrastructure is started with its own
        `--served-model-name` (km-extract-1 vs km-extract-2) so the LiteLLM route table can
        address them separately — the `id`s differ BY DESIGN and always will. Comparing them
        false-flipped every start-up to affinity with a DISPATCH_ENGINE_MISMATCH alert (found
        in the live pre-flight; observed served ['km-extract-1'] vs ['km-extract-2']).
        `root` is the checkpoint both report ("Qwen/Qwen3.6-35B-A3B-FP8") and is exactly what
        the session-50 PoC used to verify the two engines were interchangeable.
        """
        return (tuple(ident.get("weights") or ()), ident.get("max_model_len"))

    def _pin_to_affinity() -> None:
        """Stop splitting documents across engines — IN PLACE, mid-flight.

        The scheduler keeps its tickets, waiters and per-engine tally (it reads placement off
        `self.dc` on every pick), so this is safe to call from the housekeeper long after the
        plane started admitting; only the placement rule changes. Idempotent.
        """
        nonlocal dc
        if dc.placement == "affinity":
            return
        dc = replace(dc, placement="affinity")
        sched.dc = dc
        app.state.dc = dc
        if dc.claim_plane_free_placement:
            # C8: waiters already widened to both extract engines keep their SET across the flip
            # (branch review MINOR-1, executed probe) — re-pin the queued claim-plane chat waiters
            # to the served engine, which is what a fresh waiter gets under affinity.
            served = generate_model(cfg)
            if served in dc.engines:
                n = sched.repin_lane_to("claim_plane", served)
                log.warning(
                    "dispatch: affinity pin re-pinned %d queued claim-plane waiter(s) to %s",
                    n,
                    served,
                )

    app.state.pin_to_affinity = _pin_to_affinity  # exposed for the C8 enqueue-then-flip pin

    async def _read_engine_seqs(spec) -> int | None:
        """OI-1320 (owner R-147-263): NO engine read — always None, so a seq-capped engine's cap is the owner's stated
        serve (the serve-arrangement record) or km.toml, never an engine's ``/metrics``. (The former reader GET the
        ``[hosts.urls]`` host's ``/metrics`` for a labelled ``max_num_seqs`` no vLLM release exposes, design E1.) A test
        seam (``app.state.engine_seqs_reader``) only."""
        return None

    app.state.engine_seqs_reader = _read_engine_seqs

    def _seq_capped(spec) -> bool:
        return spec.capability in darr.SEQ_CAPPED_CAPABILITIES

    def _apply_engine_seqs() -> None:
        """Re-resolve the caps with ``app.state.engine_seqs`` injected (record + km.toml unchanged) and swap ONLY the
        cap fields in place — never a url/gpu/direct/floors change (those stay a ``km dispatch reload`` act)."""
        nonlocal dc
        fresh = load_dispatch(
            app.state.cap_cfg,
            phase=dc.phase,
            arrangement=app.state.arrangement,
            engine_seqs=dict(app.state.engine_seqs),
        )
        engines = {
            n: replace(
                spec,
                cap=fresh.engines[n].cap,
                cap_source=fresh.engines[n].cap_source,
                arrangement_stated_at=fresh.engines[n].arrangement_stated_at,
                cap_note=fresh.engines[n].cap_note,
            )
            if n in fresh.engines
            else spec
            for n, spec in dc.engines.items()
        }
        dc = replace(dc, engines=engines)
        sched.apply_config(dc)
        app.state.dc = dc

    async def _cap_check(event: str) -> None:
        """Start-up / reload: read the engine value of every seq-capped (and min-ruled) engine, the identity of every
        seq-capped engine (for ``cap_stale``), then raise the cap alerts. Best-effort: never raises."""
        targets = [
            spec
            for spec in dc.engines.values()
            if spec.url and (_seq_capped(spec) or spec.capability in darr.MIN_RULED_CAPABILITIES)
        ]

        async def _one(spec) -> int | None:
            # Bounded per engine AND read concurrently: start-up waits at most ~PROBE_TIMEOUT_S for all of them.
            try:
                return await asyncio.wait_for(app.state.engine_seqs_reader(spec), PROBE_TIMEOUT_S)
            except Exception:  # noqa: BLE001 — unread, never a failure (incl. the timeout)
                return None

        got = await asyncio.gather(*(_one(spec) for spec in targets))
        seqs: dict[str, int] = {
            spec.name: n
            for spec, n in zip(targets, got, strict=True)
            if isinstance(n, int) and not isinstance(n, bool) and n > 0
        }
        app.state.engine_seqs = seqs
        if seqs:
            _apply_engine_seqs()
        # OI-1320: the cap_stale identity is the STATED one (no engine read), for every seq-capped engine, url or not.
        for spec in dc.engines.values():
            if _seq_capped(spec):
                app.state.cap_identity[spec.name] = _stated_identity(spec.name)
        _cap_alerts(event)

    async def _refresh_cap_identity(engines) -> None:
        """REVIEW-post-ing1 m3: a REAL /reload refreshes the ``cap_stale`` identity of every seq-capped engine (never
        ``engine_identity``: extract affinity is not touched), so a restatement clears STALE without a restart. OI-1320:
        the identity is the STATED one (``_stated_identity``; no engine read). Best-effort: never raises."""
        try:
            for s in engines.values():
                if _seq_capped(s):
                    app.state.cap_identity[s.name] = _stated_identity(s.name)
        except Exception:  # noqa: BLE001 — never undoes a reload
            return

    def _cap_stale(name: str) -> str:
        spec = dc.engines.get(name)
        if spec is None:
            return "unread"
        entry = app.state.arrangement.entry(name) if app.state.arrangement is not None else None
        # OI-1320 (lane s147-hostreads2): the cap entry against the model the owner states now
        # (darr.stated_identity_verdict); no engine host, and no stored engine-read text decides it.
        if entry is None:
            return darr.cap_stale_value(spec.cap_source, None)
        verdict, _ = darr.stated_identity_verdict(name, entry, app.state.cap_identity.get(name))
        return darr.cap_stale_value(spec.cap_source, darr.verdict_match(verdict))

    def _record_identity(name: str) -> tuple[str | None, str | None]:
        """OI-975: the RECORD side of ``cap_stale`` — the alias's entry judged against the owner's statement
        (:func:`darr.stated_identity_verdict`: ``stated`` | ``not_stated`` | ``stale`` | ``restate``) and its note;
        ``(None, None)`` when no entry states the alias. Lane s147-hostreads2: a stored ``identity_unread`` text (the
        retired engine read's) is never rendered."""
        entry = app.state.arrangement.entry(name) if app.state.arrangement is not None else None
        if entry is None:
            return None, None
        return darr.stated_identity_verdict(name, entry, app.state.cap_identity.get(name))

    def _cap_alerts(event: str, *, fallback_alerts: bool = True) -> None:
        """Fallback is never silent (A-2): ONE DISPATCH_CAP_FALLBACK per seq-capped engine admitted on km.toml, per
        start / reload; a malformed record raises it even when nothing is admitted. ONE DISPATCH_ARRANGEMENT_STALE per
        stale entry; ONE DISPATCH_ARRANGEMENT_DISAGREES per engine-vs-statement disagreement (D-51 A-1). At start-up,
        ONE DISPATCH_ARRANGEMENT_UNRESTATED when a seq-capped alias has no statement since the last phase switch.
        OI-975: ONE DISPATCH_ARRANGEMENT_IDENTITY_UNREAD per arrangement-sourced, seq-capped alias whose ``cap_stale``
        is ``unread`` BECAUSE its record entry has no stated baseline (``not_stated`` / ``restate``,
        :func:`darr.stated_identity_verdict`), per statement: the staleness check is blind for it. An engine the
        dispatcher merely could not read (down) is not this alert — down detection owns that. Notify only — never an automatic act (R-122-29 posture)."""
        st = app.state.arrangement_state
        fallback = sorted(
            n
            for n, spec in dc.engines.items()
            if fallback_alerts
            and _seq_capped(spec)
            and dc.admits(n)
            and spec.cap_source == darr.CAP_SOURCE_TOML
        )
        for n in fallback:
            _raise_alert(
                "DISPATCH_CAP_FALLBACK",
                {
                    "engine": n,
                    "event": event,
                    "cap": dc.engines[n].cap,
                    "record": st.get("state"),
                    "path": st.get("path"),
                    "error": st.get("error"),
                    "phase": dc.phase,
                },
            )
        if fallback_alerts and st.get("state") == "malformed" and not fallback:
            _raise_alert(
                "DISPATCH_CAP_FALLBACK",
                {
                    "engine": None,
                    "event": event,
                    "record": "malformed",
                    "path": st.get("path"),
                    "error": st.get("error"),
                    "phase": dc.phase,
                },
            )
        for n, spec in sorted(dc.engines.items()):
            if spec.cap_source == darr.CAP_SOURCE_ARRANGEMENT and _cap_stale(n) == "true":
                key = ("stale", n, spec.arrangement_stated_at)
                if key not in app.state.cap_alerted:
                    app.state.cap_alerted.add(key)
                    entry = app.state.arrangement.entry(n) if app.state.arrangement else None
                    _raise_alert(
                        "DISPATCH_ARRANGEMENT_STALE",
                        {
                            "engine": n,
                            "cap": spec.cap,
                            "stated_at": spec.arrangement_stated_at,
                            # review m2 (lane s147-hostreads2): a legacy entry's ``engine`` address is an artefact
                            # of the retired engine read (R-147-263) — never carried (as show --json drops it)
                            "recorded_identity": {
                                k: v for k, v in entry.identity.items() if k != "engine"
                            }
                            if entry and entry.identity
                            else None,
                            "observed": app.state.cap_identity.get(n),
                            "url": spec.url,
                            "phase": dc.phase,
                        },
                    )
            if (
                spec.cap_source == darr.CAP_SOURCE_ARRANGEMENT
                and _seq_capped(spec)
                and _cap_stale(n) == "unread"
            ):
                status, note = _record_identity(n)
                if status in darr.VERDICTS_UNBASED:
                    key = ("identity_unread", n, spec.arrangement_stated_at)
                    if key not in app.state.cap_alerted:
                        app.state.cap_alerted.add(key)
                        _raise_alert(
                            "DISPATCH_ARRANGEMENT_IDENTITY_UNREAD",
                            {
                                "engine": n,
                                "cap": spec.cap,
                                "stated_at": spec.arrangement_stated_at,
                                "identity_status": status,
                                "identity_note": note,
                                "url": spec.url,
                                "phase": dc.phase,
                            },
                        )
            if spec.cap_note:
                key = ("disagree", n, spec.cap_note)
                if key not in app.state.cap_alerted:
                    app.state.cap_alerted.add(key)
                    _raise_alert(
                        "DISPATCH_ARRANGEMENT_DISAGREES",
                        {"engine": n, "cap": spec.cap, "note": spec.cap_note, "phase": dc.phase},
                    )
        if event in ("start", "reload"):
            # P1-REHEARSE (s142): the /status list is re-derived on an applied reload too, so a restatement clears the
            # `km status` WARN row without a restart; the ALERT stays once, at start-up.
            text = _live_toml_text()
            since = darr.last_phase_switch_date(text) if text else None
            un = darr.unrestated(
                app.state.arrangement, [n for n, s in dc.engines.items() if _seq_capped(s)], since
            )
            app.state.arrangement_unrestated = un
            if un and event == "start":
                _raise_alert(
                    "DISPATCH_ARRANGEMENT_UNRESTATED",
                    {
                        "engines": un,
                        "since": since.isoformat() if since else None,
                        "phase": dc.phase,
                    },
                )

    def _cap_overlay() -> dict:
        """Per engine, for /status — the SERVER overlay, never sched.snapshot() (the persisted key set is unchanged)."""
        return {
            n: {
                "cap_source": spec.cap_source,
                "arrangement_stated_at": spec.arrangement_stated_at,
                "cap_stale": _cap_stale(n),
                # OI-975: the record side of cap_stale (None = no entry states the alias)
                **dict(zip(("identity_status", "identity_note"), _record_identity(n), strict=True)),
                "seq_capped": _seq_capped(spec),
                "cap_note": spec.cap_note,
                "engine_max_num_seqs": app.state.engine_seqs.get(n),
            }
            for n, spec in dc.engines.items()
        }

    async def _identity_check() -> None:
        """Design §2.8 / OI-116: the two extract engines must be serving the SAME weights.

        Free placement assumes they are interchangeable — a document's chunks may be split
        across both. If they are not, splitting a document across them silently mixes two
        models' output in one saturation store. We cannot fix the serving from here, so we
        stop splitting: `placement="affinity"` pins every document to one engine, and the
        alert tells the owner to fix the model host. The scheduler is REBUILT before the app
        serves anything, so no admission is ever made under the stale placement.

        Identity is the WEIGHTS (`_fingerprint`), never the served alias — the aliases differ
        on every engine by design.
        """
        # OI-1320 (R-147-263 / R-147-264): the weights are the owner's STATEMENT, never an engine read.
        ident: dict[str, dict | None] = {}
        for spec in dc.engines.values():
            if spec.capability == "extract":
                stated = _stated_identity(spec.name)
                # the /status engine_identity shape is unchanged: the statement's time serves cap_stale only
                ident[spec.name] = (
                    {k: v for k, v in stated.items() if k != "at"} if stated is not None else None
                )
        app.state.engine_identity = ident
        seen = [_fingerprint(v) for v in ident.values() if v is not None]

        def _differ(a: tuple, b: tuple) -> bool:
            # OI-1320: a statement need not state the window; a window is compared only when both sides state one
            # (the rule of darr.identity_matches_stated). Weights always decide.
            return a[0] != b[0] or (a[1] is not None and b[1] is not None and a[1] != b[1])

        if len(seen) > 1 and any(_differ(v, seen[0]) for v in seen):
            _pin_to_affinity()
            _note_mismatch(None, "startup_cross_engine")
            _raise_alert(
                "DISPATCH_ENGINE_MISMATCH",
                {"engine_identity": ident, "placement": dc.placement, "phase": dc.phase},
            )

    async def _gateway_timeout_check() -> None:
        """Plan TIMEOUT row 4f (R-122-29: the alert compares against the gateway's SETTING, not a
        mirror that may have drifted). ONE read-only ``GET <gateway>/model/info`` THROUGH THE
        GATEWAY (R-118-26: no engine host is contacted; no inference), bearer = this process's
        gateway key, bounded at 8 s, NEVER raising and NEVER blocking start-up (R-121-10's spirit:
        a check reports). Compares each admit-mode generating alias's ``litellm_params.timeout``
        with ``[extraction].gateway_timeout_s``; logs the verdict and renders it on /status.

        It RAISES NOTHING (plan TIMEOUT r10 lane scope): the
        ``dispatch.timeout_config:gateway_mirror`` alert is plan outage's writer, and the fix is
        the controller's gateway-mirror commit — this read changes no value.
        """
        mirror = deadline_params.gateway_s
        aliases = sorted(
            name
            for name, spec in dc.engines.items()
            if dc.mode == "admit" and not spec.exempt and spec.capability not in _NON_GENERATING
        )
        reads = int(app.state.gateway_timeout.get("reads") or 0) + 1
        prev_verdict = app.state.gateway_timeout.get("state")
        state: dict = {
            "mirror": mirror,
            "served_by_alias": None,
            "agree": None,
            "reads": reads,
            "read_at": round(time.time(), 3),
        }
        if not aliases:
            app.state.gateway_timeout = {**state, "state": "not_compared"}
            return
        headers = {"Authorization": f"Bearer {cfg.llm_api_key}"} if cfg.llm_api_key else {}
        body = None
        try:
            r = await app.state.upstream_client.get(
                app.state.upstream + MODEL_INFO_PATH, headers=headers, timeout=GATEWAY_READ_S
            )
            body = r.json() if r.status_code == 200 else None
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — an unreadable setting is a reported state
            body = None
        served = alias_timeouts_from_model_info(body)
        by_alias = {a: served.get(a) for a in aliases}
        if body is None or any(v is None for v in by_alias.values()):
            verdict = "unreadable"
            agree = None
        else:
            agree = all(abs(float(v or 0.0) - mirror) < 1e-6 for v in by_alias.values())
            verdict = "agree" if agree else "disagree"
        app.state.gateway_timeout = {
            **state,
            "served_by_alias": by_alias,
            "agree": agree,
            "state": verdict,
        }
        # Plan OUTAGE Row 3 (b) (timeout row 4f's seam): a disagree / unreadable reading raises
        # dispatch.timeout_config:gateway_mirror through the tracker's ONE writer (once while open);
        # OI-618: an agree reading on a RE-READ closes it (one health.clear).
        tracker.gateway_mirror(app.state.gateway_timeout)
        if reads > 1 and verdict == prev_verdict:
            return  # a re-read that changed nothing logs nothing (the journal is not a 5-minute ticker)
        if verdict == "agree":
            log.info("dispatch: gateway timeout setting agrees with the mirror (%s s)", mirror)
        else:
            log.warning(
                "dispatch: gateway timeout setting %s — mirror [extraction].gateway_timeout_s = %s, "
                "served by alias %s",
                verdict.upper(),
                mirror,
                by_alias,
            )

    def _note_mismatch(engine: str | None, drift: str) -> None:
        """Record one identity mismatch for `/status` (OI-244 residual ii). `engine` is None
        for the start-up cross-engine check, which names no single culprit."""
        app.state.identity_mismatches.append(
            {"engine": engine, "drift": drift, "at": round(time.time(), 3)}
        )

    async def _trial(name: str, path: str, body: dict[str, Any]) -> None:
        """One recovery trial of the url-less engine ``name`` through the gateway (TRIAL_CAPABILITIES). A 2xx restores
        it; anything else leaves it down until the next probe interval. Never raises."""
        headers = {"Authorization": f"Bearer {cfg.llm_api_key}"} if cfg.llm_api_key else {}
        try:
            r = await app.state.upstream_client.post(
                app.state.upstream + path, json=body, headers=headers, timeout=TRIAL_TIMEOUT_S
            )
            ok = 200 <= r.status_code < 300
            if not ok:
                log.info("dispatch: recovery trial of %s answered %d", name, r.status_code)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — a failed trial is data, not a crash
            log.info("dispatch: recovery trial of %s failed: %s", name, type(exc).__name__)
            ok = False
        if ok and name in app.state.down:
            sched.mark_down(name, False)
            # OI-1320 / OI-1321 m5: a generated trial answer is the evidence (no /v1/models is asked any more), so the
            # timeouts-only heuristic is raised with the trial's wording.
            tracker.restored(name, answers_models=False, answered_trial=True)
            app.state.unidentified.discard(name)
            log.warning(
                "dispatch: engine %s answered a trial request through the gateway — back in rotation",
                name,
            )

    def _start_trial(name: str, spec: Any) -> None:
        """Start ``name``'s recovery trial as its own task unless one is in flight or its capability has none."""
        req = trial_request(spec, cfg.toml)
        if req is None:
            return
        task = app.state.trials.get(name)
        if task is not None and not task.done():
            return
        app.state.trials[name] = asyncio.create_task(_trial(name, *req))

    async def _probe_down_engines() -> None:
        """A down engine comes back when ONE TRIAL REQUEST THROUGH THE GATEWAY answers (OI-1320; owner R-147-263).

        Every engine, with or without a ``[hosts.urls]`` row, recovers the same way: its capability's own request
        shape (:func:`trial_request`) through the gateway, at most one in flight per engine, every DOWN_PROBE_EVERY_S.
        The former ``GET <[hosts.urls]>/v1/models`` probe and its same-weights check (OI-244) are gone: the engine host
        is never contacted, and the weights are the owner's statement (R-147-264; the start-up cross-engine check
        compares the STATED weights). An engine whose capability has no trial (km-verify, an external route) is
        cleared only by a restart, as before.
        """
        for name in sorted(app.state.down):
            spec = dc.engines.get(name)
            if spec is None:
                continue
            try:
                _start_trial(name, spec)
            except Exception:  # noqa: BLE001 — OI-1321 m4: one bad trial build never aborts the pass
                log.exception(
                    "dispatch: recovery trial of %s could not be built; it stays down", name
                )

    async def _seed_open_alerts() -> None:
        """Plan OUTAGE Row 3 (a)/(b)/(d) at start-up: seed the open-episode set from the alert stream (a restart
        neither re-alerts nor orphans an open episode) and queue the start-up CLEARS (every timeout_config key — the
        configuration reloaded — and orchestrator.outage:dispatcher — the dispatcher answers again). One bounded,
        index-backed read (``km.health.store.open_alerts``, the 0038 partial indexes) on a worker thread, bounded at
        SEED_READ_S; BEST-EFFORT like the mirror: no DSN -> an empty seed; a failed read never blocks start-up."""
        if not cfg.database_url:
            return

        def _read() -> dict:
            from km.health import store

            with dstatus.dispatch_engine(cfg).connect() as conn:
                return store.open_alerts(conn)

        try:
            open_now = await asyncio.wait_for(asyncio.to_thread(_read), timeout=SEED_READ_S)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — a failed seed read never blocks start-up
            log.exception("dispatch: start-up alert seed read failed; seeding nothing")
            return
        cleared = tracker.seed(open_now)
        log.info(
            "dispatch: seeded %d open outage episode(s); start-up clears queued: %s",
            len(tracker.episodes),
            cleared,
        )

    async def _mirror(snap: dict, now: float) -> None:
        """The 60 s `dispatch.snapshot` row plus any queued alerts, in ONE transaction.

        Stall alerts are raised HERE because a stall is a property of the tally, not of any
        one forward: once per transition into the stalled set, never once per tick.

        Plan OUTAGE Row 3: the same transaction writes the tracker's queued rows (outage episodes, timeout-configuration
        alerts, suspect namings and clears), and — on a snapshot cycle — makes the reads only km-dispatch acts on:
        (d) the orchestrator outage keys are CLEARED when the cycle saw a 2xx forward (under the writer's advisory
        lock), and (e) each open SUSPECT episode's two PK reads (its document held? its job still queued/running?).
        """
        stalled = set(snap.get("stalled") or [])
        for engine in sorted(stalled - app.state.stalled_alerted):
            _raise_alert("DISPATCH_STALLED", dstatus.alert_ref(snap, engine))
        app.state.stalled_alerted = stalled
        due = now - app.state.last_snapshot_at >= app.state.snapshot_every_s
        alerts = list(app.state.pending_alerts)
        if not due and not alerts and not tracker.pending:
            return
        if not cfg.database_url or now < app.state.audit_retry_at:
            # Nothing to mirror to (or backing off after a failure). Alerts stay queued and
            # were logged when raised; the snapshot is simply skipped for this interval.
            if due:
                app.state.last_snapshot_at = now
            return
        rows: list[Emit] = tracker.drain()
        saw_2xx = tracker.take_saw_2xx() if due else False
        targets = tracker.suspect_targets() if due else []

        def _write() -> list[tuple[str, int | None, str | None, bool]]:
            reads: list[tuple[str, int | None, str | None, bool]] = []
            with dstatus.dispatch_engine(cfg).begin() as conn:
                if due:
                    dstatus.write_snapshot(conn, snap)
                for kind, ref in alerts:
                    dstatus.write_alert(conn, kind, ref)
                for row in rows:
                    dstatus.write_row(conn, row.action, row.ref)
                if saw_2xx:
                    _clear_orchestrator_keys(conn)
                for engine, job_id, doc_id in targets:
                    reads.append(dstatus.suspect_reads(cfg, conn, engine, job_id, doc_id))
            return reads

        try:
            reads = await asyncio.to_thread(_write)
        except asyncio.CancelledError:
            raise
        except Exception:
            # The mirror is best-effort by design; back off so a Postgres outage does not
            # turn the 1 s housekeeper into a 1 s reconnect storm.
            log.exception("dispatch: audit mirror failed; backing off %.0f s", SNAPSHOT_BACKOFF_S)
            app.state.audit_retry_at = now + SNAPSHOT_BACKOFF_S
            tracker.requeue(
                rows
            )  # kept (they were logged when raised), re-tried after the back-off
            if saw_2xx:
                tracker.saw_2xx = True  # the clear is re-tried on the next snapshot cycle
            if due:
                app.state.last_snapshot_at = now
            return
        del app.state.pending_alerts[: len(alerts)]
        for engine, held_audit, status, found in reads:
            tracker.suspect_read(
                engine,
                held_audit_id=held_audit,
                job_status=status,
                job_found=found,
            )
        if due:
            app.state.last_snapshot_at = now

    def _clear_orchestrator_keys(conn) -> None:
        """Row 3 (d): close the orchestrator's outage keys that are open — a 2xx forward this cycle proves the
        dispatcher and the gateway answer. Under the writer's own advisory lock per key, so an open racing this clear
        is either before it (cleared) or after it (stays open). One bounded open_alerts read."""
        from km.health import store

        for key in sorted(("orchestrator.outage:dispatcher", "orchestrator.outage:gateway")):
            dstatus.lock_key(conn, key)
        for row in orchestrator_clears(store.open_alerts(conn)):
            dstatus.write_row(conn, row.action, row.ref)
            log.warning("dispatch %s: %s", row.action, row.ref)

    def _maybe_reread_gateway(now: float) -> None:
        """OI-618: start a gateway-setting re-read when the cadence is due — as its own task (never awaited by the
        housekeeper, like the start-up read) and never two at once. Admit mode only: observe mode compares nothing."""
        every = float(app.state.gateway_reread_s or 0.0)
        if every <= 0 or dc.mode != "admit" or now - app.state.gateway_read_at < every:
            return
        task = getattr(app.state, "gateway_check", None)
        if task is not None and not task.done():
            return
        app.state.gateway_read_at = now
        app.state.gateway_check = asyncio.create_task(_gateway_timeout_check())

    async def _housekeep(app: FastAPI) -> None:
        while True:
            await asyncio.sleep(app.state.tick_s)
            try:
                now = clock()
                if app.state.down and now - app.state.last_probe_at >= app.state.probe_every_s:
                    app.state.last_probe_at = now
                    await _probe_down_engines()
                tracker.tick()  # Row 3 (a): the quiet close of a restored engine's episode
                _maybe_reread_gateway(now)
                async with cond:
                    for ticket in sched.expire_tickets():
                        for cwid, adm in list(app.state.admitted.items()):
                            if adm["ticket"] == ticket:
                                del app.state.admitted[cwid]
                    for swid in sched.ghosts(older_than_s=2 * app.state.poll_s):
                        sched.cancel(swid)
                        for cwid, v in list(app.state.waiter_map.items()):
                            if v == swid:
                                del app.state.waiter_map[cwid]
                    _drain()
                    cond.notify_all()
                    snap = sched.snapshot()
                await _mirror(snap, clock())
            except asyncio.CancelledError:
                raise
            except Exception:
                # One bad sweep must not silently kill ghost cleanup / ticket expiry / drain for
                # the rest of the process lifetime — log and keep the loop alive for next tick.
                log.exception("housekeeper sweep failed; will retry next tick")

    app.state.drain = _drain

    @app.post("/acquire")
    async def acquire(request: Request):
        body = await request.json()
        model = str(body.get("model"))
        if model in PATH_ROUTE_ALIAS.values() and model not in dc.engines:
            # Fail CLOSED (lane dispatch-d3): a path route's engine that this process does not serve (no engine row,
            # or not in this phase's set) is refused in BOTH modes — in observe mode it would otherwise get the
            # uncounted observe grant, and its cap would bind nowhere.
            return JSONResponse(
                {"error": "engine not served", "model": model, "phase": dc.phase}, status_code=409
            )
        if dc.mode == "observe" and not dc.admits(model):
            # Observe mode places nothing, so there is no engine and no rate (plan TIMEOUT row
            # 1c): every retrieval-phase call keeps its fixed timeout by construction. The ONE
            # exception is an always-admitted engine (`dc.admits`: the d3 decision engine, cap
            # owner-ruled): its request falls through to the admit path below and is ticketed
            # and counted against its cap in this mode too.
            return {
                "admitted": True,
                "ticket": "observe",
                "endpoint": model,
                "exempt": True,
                "rate": None,
            }
        if model not in dc.engines:
            return JSONResponse(
                {"error": "engine not served", "model": model, "phase": dc.phase}, status_code=409
            )
        cwid = body.get("wid") or uuid.uuid4().hex
        async with cond:
            adm = _pop_admitted(cwid)
            if adm is not None:
                return adm
            if cwid not in app.state.waiter_map:
                stage = body.get("stage")
                lane = dc.lane_for(stage)
                engines: frozenset[str] = frozenset()
                capability = dc.engine(model).capability
                if lane == "claim_plane":
                    served = generate_model(cfg)
                    # Lane dispatch-d3 (review r1 NIT 8): observe mode reaches this branch only for an always-admitted
                    # engine (a d3 acquire carrying a claim-plane stage). If the generation engine is not in this
                    # phase's [hosts.map] the 409 below names IT, not the d3 engine; the d3 request is refused either
                    # way, never misplaced. Not reachable on today's configuration.
                    if served not in dc.engines:
                        return JSONResponse(
                            {"error": "engine not served", "model": served, "phase": dc.phase},
                            status_code=409,
                        )
                    # WHY the `model == served` guard (incident, embeddings-from-resolve
                    # misroute, 2026-08-24 ON arm): claim-plane STAGES (resolve/relate/
                    # contradict/regen_pages) issue both the chat-plane claim call AND plain
                    # embedding calls (resolve's candidate-blocking embed_texts, model=
                    # km-embed-text-ingestion) — the lane is a property of the STAGE, not of
                    # every request that stage happens to make. Pinning on lane alone routed
                    # embed acquires to generate_model()'s chat engine too; the ticketed forward
                    # then rewrote body["model"] to km-extract-1 on /v1/embeddings, vLLM's chat
                    # engine 404'd, LiteLLM counted the 404s as deployment failures, a cooldown
                    # fired, and the resulting 429 storm killed the ON arm (LiteLLM:
                    # "NotFoundError 404 {'detail': 'Not Found'}. Received Model
                    # Group=km-extract-1" on the embeddings route). Only the request actually
                    # naming the claim-plane chat engine gets pinned to it; any other model from
                    # a claim-plane stage (embeds today; anything else tomorrow) falls through to
                    # normal by-requested-model handling — for the ingestion km-embed-* that is
                    # CAPPED admission on its own engine since plan EMBEDCAP (R-122-24: cap 1,
                    # lane-scheduled by policy._pick; no embed floors, so fair rotation only; the
                    # retrieval embeds stay exempt — the retrieval phase is observe-only). The
                    # waiter's lane stays "claim_plane" either way (set above from the stage) so
                    # the extract-1 floor logic still sees claim-plane chat waiters; it's harmless
                    # on an embed waiter since floors are matched by capability too.
                    if model == served:
                        capability = dc.engine(served).capability
                        # C8 (D-IMPL-297 / R45): the lever, ON under FREE placement only,
                        # leaves the set EMPTY so `enqueue` widens it to every engine of the
                        # capability. Under `affinity` (see `_pin_to_affinity`) and OFF the
                        # claim plane stays pinned to the served engine — the OI-102 posture.
                        if dc.claim_plane_free_placement and dc.placement == "free":
                            engines = frozenset()
                        else:
                            engines = frozenset({served})
                owner = parse_owner(body.get("owner"))
                if owner is None:
                    return JSONResponse(
                        {"error": "bad owner", "owner": body.get("owner")}, status_code=400
                    )
                w = Waiter(
                    wid=next(wids),
                    capability=capability,
                    lane=lane,
                    stage=stage,
                    job_id=body.get("job_id"),
                    doc_id=body.get("doc_id"),
                    priority=int(body.get("priority", 0)),
                    enqueued_at=clock(),
                    engines=engines,
                    last_poll_at=clock(),
                    owner=owner,
                )
                sched.enqueue(w)
                app.state.waiter_map[cwid] = w.wid
            else:
                sched.touch(app.state.waiter_map[cwid])
            _drain()
            adm = _pop_admitted(cwid)
            if adm is not None:
                return adm
        deadline = clock() + app.state.poll_s
        while clock() < deadline:
            if await request.is_disconnected():
                async with cond:
                    swid = app.state.waiter_map.pop(cwid, None)
                    if swid is not None:
                        sched.cancel(swid)
                    adm = app.state.admitted.pop(cwid, None)
                    if adm:
                        sched.release(adm["ticket"])
                return Response(status_code=499)
            async with cond:
                try:
                    await asyncio.wait_for(cond.wait(), timeout=0.5)
                except TimeoutError:
                    pass
                swid_open = app.state.waiter_map.get(cwid)
                if swid_open is not None:
                    sched.touch(swid_open)  # an open long-poll is never a ghost (Fable L)
                adm = _pop_admitted(cwid)
                if adm is not None:
                    return adm
        snap = sched.snapshot()
        swid = app.state.waiter_map.get(cwid)
        return {
            "admitted": False,
            "wid": cwid,
            "queue_index": list(app.state.waiter_map).index(cwid) + 1 if swid is not None else 0,
            "oldest_wait_s": max(
                (e["oldest_wait_s"] for e in snap["engines"].values()), default=0.0
            ),
            "engines": snap["engines"],
            "all_down_for_s": sched.all_down_for(swid) if swid is not None else None,
        }

    @app.post("/release")
    async def release(request: Request):
        body = await request.json()
        async with cond:
            ok = False
            if body.get("ticket"):
                ticket = str(body["ticket"])
                ev = app.state.forwards.get(ticket)
                if ev is not None:
                    ev.set()  # the forward's finally releases the slot
                    ok = True
                else:
                    ok = sched.release(ticket)
                    if not ok:
                        # OI-1340: a release that matched no forward and no ticket (already over, or
                        # never seen) — logged so a call that outlives its job can be traced.
                        log.info("dispatch: /release of ticket %s matched nothing", ticket)
            elif body.get("wid"):
                swid = app.state.waiter_map.pop(str(body["wid"]), None)
                if swid is not None:
                    sched.cancel(swid)
                    ok = True
                adm = app.state.admitted.pop(str(body["wid"]), None)
                if adm:
                    ok = sched.release(adm["ticket"]) or ok
            _drain()
            cond.notify_all()
        return {"released": ok}

    @app.post("/reload")
    async def reload_config(dry_run: bool = False):
        """OI-590 / R-122-19 (owner, "A"): re-read km.toml and apply cap / floor / host changes IN PLACE.

        No ticket, waiter, down mark or in-flight forward is touched — the scheduler swaps each engine's spec and
        the next drain admits under the new caps (a raised cap admits queued waiters at once; a lowered cap
        preempts nothing). Adding or removing an engine — and every other restart-only change (``reload_diff``) —
        REFUSES the WHOLE reload (409) with every reason named; nothing is applied. A km.toml that does not load
        (a malformed key) answers 400 and the running configuration stays — a reload never takes the dispatcher
        down, where a restart onto the same file would not start. Each applied reload queues one
        ``dispatch.reload`` audit row (the 60 s mirror writes it); a refused one is logged and returned only.

        Post-ING-1 (A): the serve-arrangement record is re-read too (a restated serve = ``km serve-arrangement set``
        + ``km dispatch reload``); a MALFORMED record answers 400, keeps the running caps and raises
        DISPATCH_CAP_FALLBACK. ``?dry_run=true`` computes the same answer and applies NOTHING (REREVIEW m4: the CLI's
        ``--expect-alias`` guard decides BEFORE the real POST, so a pending gpu/url/direct change is refused before
        it could be applied).
        """
        nonlocal dc
        try:
            new_cfg = await asyncio.to_thread(app.state.reload_config)
            new_arr, new_arr_state = _read_arrangement(new_cfg)
            if new_arr_state["state"] == "malformed":
                raise darr.ArrangementError(new_arr_state["error"])
            new_dc = load_dispatch(
                new_cfg,
                phase=dc.phase,
                arrangement=new_arr,
                engine_seqs=dict(app.state.engine_seqs),
            )
            new_phase = load_dispatch(new_cfg, arrangement=new_arr).phase
            new_deadline = load_deadline_params(new_cfg.toml)
        except Exception as exc:  # noqa: BLE001 — a bad file is reported, never applied
            log.warning("dispatch: reload REFUSED — the configuration does not load: %s", exc)
            if isinstance(exc, darr.ArrangementError) and not dry_run:
                app.state.arrangement_state = {
                    **app.state.arrangement_state,
                    "reload_error": str(exc),
                }
                _raise_alert(
                    "DISPATCH_CAP_FALLBACK",
                    {
                        "engine": None,
                        "event": "reload",
                        "record": "malformed",
                        "error": str(exc),
                        "phase": dc.phase,
                        "kept": "the running caps",
                    },
                )
            return JSONResponse(
                {"reloaded": False, "error": f"{type(exc).__name__}: {exc}"}, status_code=400
            )
        applied, refused = reload_diff(
            dc, new_dc, placement_configured=app.state.placement_configured
        )
        if new_phase != dc.phase:
            refused.append(
                f"[system].phase {dc.phase!r} -> {new_phase!r}: a restart (the engine set)"
            )
        if new_deadline != deadline_params:
            refused.append(
                "[llm.deadline] / [extraction].gateway_timeout_s changed: restart-only "
                "(the forward timeout and the rate book are derived at start-up)"
            )
        record = {"at": round(time.time(), 3), "applied": applied, "refused": refused}
        if dry_run:
            return {
                "dry_run": True,
                "would_apply": applied,
                "refused": refused,
                "restart_required": bool(refused),
            }
        if refused:
            log.warning("dispatch: reload REFUSED (restart required): %s", refused)
            app.state.reloads.append(record)
            return JSONResponse(
                {
                    "reloaded": False,
                    "restart_required": True,
                    "refused": refused,
                    "would_apply": applied,
                },
                status_code=409,
            )
        app.state.arrangement = new_arr
        app.state.arrangement_state = new_arr_state
        app.state.cap_cfg = new_cfg
        await _refresh_cap_identity(new_dc.engines)
        if not applied:
            return {"reloaded": True, "applied": {}, "note": "no cap / floor / host change"}
        async with cond:
            dc = replace(dc, engines=new_dc.engines)
            sched.apply_config(dc)
            app.state.dc = dc
            _drain()  # a raised cap admits queued waiters NOW, not at the next housekeeper tick
            cond.notify_all()
        _cap_alerts("reload")
        app.state.reloads.append(record)
        tracker.record(dstatus.ACTION_RELOAD, {"applied": applied, "phase": dc.phase})
        log.warning("dispatch: reload APPLIED in place: %s", applied)
        rechecked = False
        if any(
            dc.engines[n].capability == "extract" and ({"url", "direct"} & set(d))
            for n, d in applied.items()
        ):
            # An extract engine now answers at a new address: re-run the start-up cross-engine identity check
            # (it pins affinity + alerts on a mismatch, exactly as at start-up).
            try:
                await _identity_check()
                rechecked = True
            except Exception:  # noqa: BLE001 — a failed probe never undoes a reload
                log.exception("dispatch: post-reload identity check failed; placement left as-is")
        return {"reloaded": True, "applied": applied, "identity_rechecked": rechecked}

    @app.get("/status")
    async def status():
        # Plan OUTAGE Row 3 (f): the snapshot and the waiter list are read in ONE synchronous section (no await
        # between them), so a waiter admitted in between cannot appear in neither; "waiters" is added HERE, never
        # inside sched.snapshot() — the persisted dispatch.snapshot row's key set stays unchanged.
        snap = sched.snapshot()
        waiters = sched.waiters()
        snap.update(
            {
                "up_since": app.state.up_since,
                "upstream": app.state.upstream,
                "observed_by_model": dict(app.state.observed),
                "engine_identity": dict(app.state.engine_identity),
                # OI-244 residuals — read by `km.dispatch.status.status_lines`.
                "placement_configured": app.state.placement_configured,
                "identity_mismatch": (
                    {
                        "n": len(app.state.identity_mismatches),
                        "last": dict(app.state.identity_mismatches[-1]),
                    }
                    if app.state.identity_mismatches
                    else None
                ),
                "unidentified": sorted(app.state.unidentified),
                # Plan TIMEOUT row 1c: added HERE, never inside sched.snapshot() — the persisted
                # dispatch.snapshot row's key set stays unchanged.
                "rates": _rates_view(),
                "gateway_timeout": dict(app.state.gateway_timeout),
                # OI-590: the hot reloads this process applied or refused (n + the last one).
                "config_reload": (
                    {"n": len(app.state.reloads), "last": dict(app.state.reloads[-1])}
                    if app.state.reloads
                    else None
                ),
                "waiters": waiters,
                # post-ING-1 (A): the record this process reads and the seq-capped aliases not restated since the
                # last phase switch (`km status` renders both).
                "arrangement": {
                    **dict(app.state.arrangement_state),
                    "unrestated": list(app.state.arrangement_unrestated),
                },
            }
        )
        # post-ING-1 (A): cap_source / arrangement_stated_at / cap_stale per engine — added to THIS response's copy
        # only; the persisted dispatch.snapshot row (written from its own sched.snapshot()) keeps its key set.
        overlay = _cap_overlay()
        for name, row in (snap.get("engines") or {}).items():
            if isinstance(row, dict) and name in overlay:
                row.update(overlay[name])
        return snap

    def _rates_view() -> dict:
        now = clock()
        return {
            e: {**rates.quantile(e, now), "last_ok_age_s": rates.last_ok_age(e, now)}
            for e in dc.engines
        }

    def _load(endpoint: str) -> tuple[int, int] | None:
        """(running, cap) on a capped engine — read directly, never via sched.snapshot()."""
        spec = dc.engines.get(endpoint)
        if spec is None or spec.exempt:
            return None
        return len(sched._running(endpoint)), spec.cap

    def _book_rate(
        endpoint: str | None,
        path: str,
        fwd,
        start_load: tuple[int, int] | None,
        forward_s: float,
    ) -> None:
        """Plan TIMEOUT row 1b: feed the rate book from one admit-mode, non-stream forward.

        Runs BEFORE the slot is released (the end load must still count this forward). Only a
        200 "ok" forward counts; a 499 (disconnect / cancel), a 502, a stream or an observe-mode
        forward books nothing. The body is parsed only on the chat route — an embeddings body
        carries vectors and no completion tokens. NEVER raises: telemetry must not fail a call.
        """
        try:
            if dc.mode != "admit" or not endpoint or fwd.status != 200 or fwd.reason != "ok":
                return
            rates.stamp_ok(endpoint, clock())
            if start_load is None or path != "/v1/chat/completions":
                return
            end_load = _load(endpoint)
            tokens = _completion_tokens(fwd.body)
            if end_load is None or tokens is None:
                return
            rates.add(
                endpoint,
                end=clock(),
                completion_tokens=tokens,
                forward_s=forward_s,
                load_frac=load_frac_mean(start_load, end_load),
            )
        except Exception:  # noqa: BLE001
            log.exception("dispatch: rate booking failed (swallowed)")

    @app.get("/v1/models")
    async def models(request: Request):
        headers = {k: v for k, v in request.headers.items() if k.lower() == "authorization"}
        r = await app.state.upstream_client.get(app.state.upstream + "/v1/models", headers=headers)
        return Response(
            content=r.content, status_code=r.status_code, media_type=r.headers.get("content-type")
        )

    async def _forward(request: Request, path: str) -> Response:
        raw = await request.body()
        ticket = request.headers.get("x-km-ticket")
        # Body is parsed BEFORE present(): a malformed body must never present a ticket (which
        # would start counting it against the engine's `used` cap) without a way back — 400
        # here leaves the ticket exactly as /acquire left it, so the explicit release below is
        # the only cleanup needed (present() was never called, so there is nothing in
        # app.state.forwards to shadow it either).
        # A PATH ROUTE names its engine by the path (PATH_ROUTE_ALIAS); `admitting` is whether THIS forward is
        # ticketed: every forward in admit mode, and an always-admitted engine's path route in observe mode too.
        path_alias = PATH_ROUTE_ALIAS.get(path)
        admitting = dc.mode == "admit" or (path_alias is not None and dc.admits(path_alias))
        if path_alias is not None and not admitting:
            # Fail CLOSED (lane dispatch-d3): observe mode and the path route's engine is not served here (no engine
            # row): never an uncounted pass-through. No ticket can be live for it, so nothing is released. In admit
            # mode `admitting` is always true and the ticket checks below answer (428, or 409 with the slot released).
            return JSONResponse(
                {"error": "engine not served", "model": path_alias, "phase": dc.phase},
                status_code=409,
            )
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            if ticket and admitting:
                async with cond:
                    sched.release(ticket)
                    _drain()
                    cond.notify_all()
            return JSONResponse({"error": "invalid JSON body"}, status_code=400)
        endpoint: str | None = None
        who: Who | None = None
        issued_at: float | None = None
        if admitting:
            adm = sched.present(ticket) if ticket else None
            if adm is None:
                return JSONResponse({"error": "ticket required or expired"}, status_code=428)
            endpoint = adm.endpoint
            if (path_alias is not None and endpoint != path_alias) or (
                path_alias is None and endpoint in PATH_ROUTE_ALIAS.values()
            ):
                # A ticket for one engine presented on another engine's route. Never forwarded: on a path route
                # the body is not rewritten, so the request would reach an engine the ticket did not pay for
                # (and a path-route ticket on a model route would have that route's body renamed to it).
                assert (
                    ticket is not None
                )  # present() returned an admission, so a ticket was presented
                async with cond:
                    sched.release(ticket)
                    _drain()
                    cond.notify_all()
                return JSONResponse(
                    {
                        "error": "ticket does not belong to this route",
                        "endpoint": endpoint,
                        "path": path,
                    },
                    status_code=409,
                )
            # Plan OUTAGE Row 3 (e): WHO this forward is for, read at present() — the upstream never sees the
            # ticket, and _note_forward_result runs BEFORE _release, so the ticket is still live here.
            info = sched.ticket_info(ticket) if ticket else None
            if info is not None:
                w, issued_at = info
                who = Who(job_id=w.job_id, doc_id=w.doc_id, stage=w.stage)
        # OI-1323 (c2): the client's LOGICAL call id (constant across its retries); absent = its own call (n3).
        call_id = request.headers.get(CALL_HEADER) or None
        # Plan OUTAGE Row 3 (b): the deadline the client DECLARED for this attempt.
        declared_s = _float_header(request.headers.get(READ_TIMEOUT_HEADER))
        deadline_kind = request.headers.get(DEADLINE_KIND_HEADER) or "fixed"
        ceiling_t_s = _float_header(request.headers.get(CEILING_T_HEADER))
        model_name = str(body.get("model")) if isinstance(body, dict) else None
        note = partial(_note_forward_result, endpoint, who=who, issued_at=issued_at, call=call_id)
        if not admitting and model_name in dc.engines and not dc.admits(model_name):
            # OI-1353: in observe mode there is no ticket and so no `endpoint` (nothing is placed, renamed, marked or
            # stamped): the outcome is noted for the model the call names, for the route_failing alert only.
            note = partial(
                _note_forward_result, model_name, issued_at=clock(), call=call_id, observed=True
            )
        if endpoint and ceiling_t_s is not None:
            # r3: a CEILING-BOUND attempt raises the timeout-configuration alert BEFORE it is sent (once per engine
            # until reload); the forward itself proceeds unchanged (R-122-29: nothing is degraded). budget / rate are
            # computed client-side and are NOT sent today — carried as null, named.
            tracker.ceiling(
                endpoint,
                {
                    "suspect": "gateway_timeout_below_budget_at_rate",
                    "model": model_name,
                    "derived_t_s": ceiling_t_s,
                    "declared_read_timeout_s": declared_s,
                    "deadline_kind": deadline_kind,
                    "gateway_s": deadline_params.gateway_s,
                    "budget": None,
                    "rate_tps": None,
                    "rate_source": None,
                    "not_sent": ["budget", "rate_tps", "rate_source"],
                    **(who.ids() if who else {}),
                },
            )
        # Plan TIMEOUT row 1b: the load at the forward START (the ticket is presented, so it
        # counts itself). None on an exempt engine and in observe mode, except the always-admitted d3 path route,
        # which is ticketed in observe mode too (lane dispatch-d3) and so has an endpoint and a load.
        start_load = _load(endpoint) if endpoint else None
        cancel = asyncio.Event()
        if ticket:
            app.state.forwards[ticket] = cancel
        released = False

        async def _release() -> None:
            # The slot goes back whatever happened — success, 408, 5xx, disconnect, /release,
            # or an exception/cancellation anywhere on the path below. Idempotent (the
            # `released` guard) because several call sites can race to fire it: the SSE
            # generator's finally, its BackgroundTask, and an outer exception handler can all
            # reach here for the same ticket. Pops app.state.forwards BEFORE sched.release so a
            # stale forwards entry can never shadow a later /release call (a /release racing in
            # after this point sees no forwards entry and falls through to sched.release, which
            # correctly reports released:false).
            nonlocal released
            if released:
                return
            if ticket:
                app.state.forwards.pop(ticket, None)
                if admitting:
                    async with cond:
                        sched.release(ticket)
                        _drain()
                        cond.notify_all()
            # Set the guard only AFTER the slot has actually been freed: if a cancellation lands
            # while awaiting the contended `cond` acquire (e.g. the SSE body_iter's `finally` on
            # a client disconnect racing another release), setting the flag first would mark this
            # ticket "released" without ever having called sched.release — the BackgroundTask's
            # retry would then see `released=True` and no-op, permanently leaking the slot
            # (presented tickets are release-only; expire_tickets skips them). Double entry after
            # a successful release is harmless: sched.release is an idempotent pop, and
            # _drain/notify_all are safe to re-run.
            released = True

        try:
            if endpoint and isinstance(body, dict) and "model" in body and path_alias is None:
                body["model"] = endpoint
                raw = json.dumps(body).encode()
            if dc.mode == "observe" and isinstance(body, dict):
                # A path route is counted under its stable name: the body names the engine's own model.
                m = path_alias or str(body.get("model"))
                app.state.observed[m] = app.state.observed.get(m, 0) + 1
            # R-134-5 (owner, session 134): a DIRECT engine's forward bypasses the LiteLLM
            # gateway — target = its [hosts.urls] host, auth = its own engine key
            # (KM_ENGINE_API_KEY_<ALIAS>). A direct engine without a configured key is a
            # CONFIG error, never a silent fallback to the gateway (a keyless direct forward
            # would be rejected upstream anyway; a gateway fallback would defeat the swap).
            eng = dc.engines.get(endpoint) if endpoint is not None else None
            if eng is not None and eng.direct:
                assert endpoint is not None  # narrowed for the key lookups below
                auth = engine_auth_headers(endpoint)
                if not auth:
                    note(502, "error")
                    await _release()
                    return JSONResponse(
                        {
                            "error": f"direct engine {endpoint} has no {engine_api_key_env(endpoint)}"
                        },
                        status_code=502,
                        headers=_state_headers(endpoint, "DirectEngineKeyMissing"),
                    )
                headers = {
                    "authorization": auth["Authorization"],
                    "content-type": request.headers.get("content-type", "application/json"),
                }
                # eng.url already carries the scheme (config._url normalizes it).
                url = f"{eng.url}{path}"
            else:
                headers = {
                    k: v
                    for k, v in request.headers.items()
                    if k.lower() in ("authorization", "content-type")
                }
                url = app.state.upstream + path

            if isinstance(body, dict) and body.get("stream") is True:
                gen = stream_with_watch(
                    app.state.upstream_client,
                    url=url,
                    headers=headers,
                    content=raw,
                    is_disconnected=request.is_disconnected,
                    timeout_s=forward_timeout_s,
                    cancel=cancel,
                )
                try:
                    first = await gen.__anext__()
                except asyncio.CancelledError:
                    await _release()
                    raise
                except Exception as exc:  # StopAsyncIteration, ConnectError, timeouts (Fable M-C)
                    note(502, "error")
                    await _release()
                    return JSONResponse(
                        {"error": "upstream stream failed to start"},
                        status_code=502,
                        headers=_state_headers(endpoint, type(exc).__name__),
                    )
                if not isinstance(first, tuple):
                    note(502, "error")
                    await _release()
                    return JSONResponse(
                        {"error": "upstream stream protocol"},
                        status_code=502,
                        headers=_state_headers(endpoint, "StreamProtocolError"),
                    )
                status_code, up_headers = first
                note(status_code, "ok", facts={"ticket": ticket})

                async def body_iter() -> AsyncIterator[bytes]:
                    try:
                        async for chunk in gen:
                            if isinstance(chunk, bytes):
                                yield chunk
                    finally:
                        await _release()

                out_headers = {
                    k: v for k, v in up_headers.items() if k.lower().startswith("x-litellm")
                }
                if endpoint:
                    out_headers["X-KM-Endpoint"] = endpoint
                out_headers.update(_state_headers(endpoint, None))
                # OI-30 precedent (ask.py:241-259): if the client is gone before Starlette
                # iterates the body, the generator's finally never runs — the BackgroundTask
                # releases regardless (_release is idempotent).
                return StreamingResponse(
                    body_iter(),
                    status_code=status_code,
                    media_type=up_headers.get("content-type", "text/event-stream"),
                    headers=out_headers,
                    background=BackgroundTask(_release),
                )
            fwd_started = time.monotonic()
            fwd = await forward_with_watch(
                app.state.upstream_client,
                method="POST",
                url=url,
                headers=headers,
                content=raw,
                is_disconnected=request.is_disconnected,
                timeout_s=forward_timeout_s,
                cancel=cancel,
            )
            forward_s = time.monotonic() - fwd_started
        except BaseException:
            # Anything after present() — including a cancellation delivered between present()
            # and the SSE branch, or any exception constructing the forward — must still
            # release. Every early return above already released explicitly (kept for clarity
            # at each site); this is the catch-all for everything else, and is a no-op there
            # thanks to the `released` guard.
            await _release()
            raise
        else:
            note(
                fwd.status,
                fwd.reason,
                forward_s=forward_s,
                declared_s=declared_s,
                facts={
                    "ticket": ticket,
                    "model": model_name,
                    "declared_read_timeout_s": declared_s,
                    "deadline_kind": deadline_kind,
                    "observed_s": round(forward_s, 3),
                    # R-122-29's "derived from rate R": computed client-side, NOT sent today (plan Row 3 (b) r4).
                    "rate_tps": None,
                    "budget": None,
                },
            )
            _book_rate(endpoint, path, fwd, start_load, forward_s)
            await _release()
        out_headers = {
            k: v
            for k, v in fwd.headers.items()
            if k.lower().startswith("x-litellm") or k.lower() == "content-type"
        }
        if endpoint:
            out_headers["X-KM-Endpoint"] = endpoint
        out_headers.update(_state_headers(endpoint, fwd.error))
        return Response(content=fwd.body, status_code=fwd.status, headers=out_headers)

    def _state_headers(endpoint: str | None, forward_error: str | None) -> dict[str, str]:
        """Plan OUTAGE Row 3 (c): the engine's state AS IT STANDS AFTER _note_forward_result (``down`` | ``up``, admit
        mode only — observe mode places nothing, except the always-admitted d3 path route, lane dispatch-d3), and on the dispatcher's OWN 502 the httpx type it failed with. The
        client's classifier (km.orchestrator.outage) reads both; the gateway ledger books both."""
        out: dict[str, str] = {}
        if endpoint:
            out[ENGINE_STATE_HEADER] = "down" if endpoint in tracker.down else "up"
            # OI-1323 (c2): the route is TRANSIENT (a failed call recovered on a retry within W_t) — a final 5xx is FREE.
            if tracker.route_transient(endpoint):
                out[ROUTE_TRANSIENT_HEADER] = "open"
        if forward_error:
            out[FORWARD_ERROR_HEADER] = forward_error
        return out

    def _route(path: str):
        async def handler(request: Request) -> Response:
            return await _forward(request, path)

        handler.__name__ = "forward_" + path.strip("/").replace("/", "_")
        return handler

    for p in FORWARD_PATHS:
        app.add_api_route(p, _route(p), methods=["POST"])
    return app


def _completion_tokens(body: bytes) -> int | None:
    """``usage.completion_tokens`` off a chat response body, or None. Never raises."""
    try:
        data = json.loads(body or b"null")
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    n = usage.get("completion_tokens")
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        return None
    return n


def _gateway_root(base_url: str) -> str:
    b = base_url.rstrip("/")
    return b[:-3] if b.endswith("/v1") else b


#: the production dispatcher's port (km-dispatch.socket; every KM_DISPATCH_URL in /etc/km/env names it)
PRODUCTION_LISTEN_PORT = 4100
LISTEN_PORT_ENV = "KM_DISPATCH_LISTEN_PORT"
#: set by the STORE-P clone launcher (scripts/store-p/clone_pair.py) in every process it runs against a clone pair
CLONE_CHILD_ENV = "KM_CLONE_CHILD"


def listen_target(environ: Mapping[str, str] | None = None) -> tuple[str, int | None]:
    """Where this dispatcher listens: ``("fd", None)`` (the systemd socket) or ``("tcp", port)`` on 127.0.0.1.

    Production is unchanged: with no ``KM_DISPATCH_LISTEN_PORT`` it is the socket fd when systemd passes one, else
    127.0.0.1:4100. A clone-pair dispatcher (``KM_CLONE_CHILD`` set) must name its own lane port: it never takes the
    systemd socket and never 4100, so it cannot stand in for production even while production's socket is stopped
    (STORE-P review D-118 O1). Raises SystemExit (exit 2) on a refusal."""
    env = os.environ if environ is None else environ
    clone = bool(env.get(CLONE_CHILD_ENV))
    raw = env.get(LISTEN_PORT_ENV, "")
    if clone:
        if env.get("LISTEN_FDS"):
            raise SystemExit(
                "REFUSED: a clone-pair dispatcher never takes a systemd socket (LISTEN_FDS is set)"
            )
        if not raw:
            raise SystemExit(
                f"REFUSED: a clone-pair dispatcher needs {LISTEN_PORT_ENV} (a lane port, never 4100)"
            )
    if not raw:
        return ("fd", None) if env.get("LISTEN_FDS") == "1" else ("tcp", PRODUCTION_LISTEN_PORT)
    if not raw.isdecimal() or not 1024 < int(raw) < 65536:
        raise SystemExit(f"REFUSED: {LISTEN_PORT_ENV}={raw!r} is not a port in 1025..65535")
    port = int(raw)
    if clone and port == PRODUCTION_LISTEN_PORT:
        raise SystemExit(
            f"REFUSED: a clone-pair dispatcher may not listen on the production port {port}"
        )
    if env.get("LISTEN_FDS"):
        raise SystemExit(
            f"REFUSED: {LISTEN_PORT_ENV} and a systemd socket (LISTEN_FDS) are both set"
        )
    return ("tcp", port)


def main() -> None:
    import uvicorn

    kind, port = listen_target()  # refuses BEFORE the app (and its config / database) is built
    app = app_factory()
    kw = {"workers": 1, "log_level": "info", "timeout_keep_alive": 75}
    if kind == "tcp" and port is not None:
        uvicorn.run(app, host="127.0.0.1", port=port, **kw)
    else:
        uvicorn.run(app, fd=3, **kw)


if __name__ == "__main__":
    main()
