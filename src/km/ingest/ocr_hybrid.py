"""OI-438 — the hybrid OCR lever, and the door that resolves ``"auto"``.

``[ocr].hybrid_enabled`` has THREE values (owner request, session 99, filed at that session's
close; the static ``true`` was ruled and deployed the same day, D-IMPL-305):

* ``true``  — the dots→Qwen hybrid, exactly as W8-4 deployed it. Dots absent still fails
  LOUDLY (the gateway's 403/404 raises ``OCRHybridConfigError`` naming the flag). That is by
  design and is not softened here: ``auto`` is the switch that turns absence into a recorded
  routing decision, it is not a rescue for ``true``;
* ``false`` — the incumbent ``km-ocr`` alone, exactly as before;
* ``auto``  — the routing follows the PRESENCE of the CERTIFIED dots engine, asked ONCE at the
  start of each OCR job. The owner switches served sets by SERVING, so the routing follows
  without a km.toml edit plus a full 45-worker restart, and retiring dots becomes reversible.

⚠ **A corpus ingested under ``auto`` is a MIX of two OCR routings**, recorded per page on
``PageText.hybrid_route`` (``"dots"`` / ``"picture_reroute"`` / ``"dots_fallback"`` / OI-472's
``"dots_selected"`` on the hybrid side, :data:`DOTS_ABSENT_ROUTE` on the incumbent side). The strata gates are keyed by
``source_type`` × ``language`` and know nothing about the route, so any expectation sheet read
over such a corpus must state the mix and count it — the per-page mark and
``documents.meta.ocr_hybrid_dots_absent_pages`` are what make that countable.

PRESENCE IS TWO READS, AND BOTH MUST SAY YES
--------------------------------------------
1. **The dispatcher declares it served.** ``km-dispatch`` owns the phase's engine set, and
   ``POST /acquire`` answers ``409 {"error": "engine not served"}`` for exactly one predicate:
   ``model not in dc.engines`` (``km/dispatch/server.py``). :func:`declared_engines` reads that
   same map off the read-only ``GET /status``, which costs no slot and cannot long-poll — the
   409 and this read are the same configuration fact, asked without taking a ticket from a
   queue the job is about to need.
2. **That engine reports the CERTIFIED weights root** through :mod:`km.common.serving` — the
   OI-421 door pattern (``km.claims.adjudication.campaign.screen_serve``). A name is not an
   identity: ``km-generate``'s weights changed under its alias without a config key moving
   (D-IMPL-288). An alias answering with other weights is NOT presence, and an unreadable or
   ambiguous root is NOT presence either.

ABSENCE IS A CONFIGURATION FACT; AN OUTAGE IS NOT
-------------------------------------------------
A fallback must never swallow an outage. The rule is recorded in the OI-438 row itself, and its
transport half is the confirmed-claims line of the lane-C round-1 review
(``eval/reports/session-99/w8-4/step3/reviews/lane-C-round1.md``: "transport AFTER the
escalate-once still raises with the incumbent NOT called"; that file's own MAJOR row 1 is a
different finding — fallback pages pooling into the scored median).

The three ABSENCE reasons are all things a reader was TOLD (:data:`DOTS_ABSENT_REASONS`). Every
failure to be told anything RAISES:

* the dispatcher unreachable, 5xx, or answering a body that is not its own
  ⇒ :class:`DispatcherUnreadable`. Ingestion workers DEMAND the dispatcher at start-up (exit 2
  without ``KM_DISPATCH_URL``), so "I could not ask" is an outage, never a declaration;
* an engine the dispatcher DECLARES ``down`` ⇒ :class:`DotsServeUnreachable`. That flag is the
  dispatcher's own outage declaration (it flips after three failed forwards), never a
  configuration fact;
* the gateway's ``/model/info`` unreadable ⇒ :class:`DotsServeUnreachable`;
* a TRANSPORT failure on the dots call mid-job ⇒ raises out of ``transcribe_page`` as it always
  has. The decision is taken ONCE, at the start of the job, and is never re-taken per page.

OI-1320 (owner R-147-263 / R-147-264, 2026-12-20): the dots WEIGHTS are no longer read off the engine host. The
root the door compares with the certified one is the owner's STATEMENT (``km.common.modelmap.stated``: the endpoint ->
model record ``km models state`` writes); no entry reads ``dots_root_unreadable`` (absence, audited per job). The
engine-host ``/v1/models`` read described below is HISTORY; the dispatcher and gateway reads still raise as described.

⚠ **WHY THE DOOR MAKES ITS OWN READS RAISE** (round-1 MAJOR-1, 2026-09-20). The identity read
does NOT go through the gateway: ``serving.engine_weights`` GETs the ENGINE's own ``/v1/models``
at the api_base the gateway reported — ``http://gpu-host:8007/v1`` for dots, while the incumbent
``km-ocr`` is a DIFFERENT engine on ``:8005`` — and ``serving.http_get_json`` swallows every
transport error to ``None``. A stopped dots container therefore produced an empty root list with
the dispatcher still declaring the engine (``dc.engines`` is phase CONFIG) and the gateway still
routing it, which the first version of this module read as ``dots_root_unreadable`` ⇒ absence
⇒ a WARN line, while the incumbent on :8005 transcribed the whole corpus. An earlier draft of
this docstring defended that with "the two reads share a gateway"; **that was false** — they do
not. So this module composes ``serving``'s two readers with a RAISING fetch of its own
(:func:`_raising_get`) and keeps ``dots_root_unreadable`` for the one case the spec means: an
engine that ANSWERS and does not name exactly one root for the alias.

NFR-1 (Locality): all three URLs are local — the dispatcher on 127.0.0.1, the LiteLLM gateway,
and the model host — and nothing here leaves the network.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from km.common.serving import (
    MODEL_INFO_PATH,
    SERVING_READ_SOURCE,
    GatewayRoute,
    gateway_alias_routes,
    route_conflicts_from_model_info,
)

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_DOTS_CERTIFIED_ROOT",
    "DOTS_ABSENT_ACTION",
    "DOTS_ABSENT_REASONS",
    "DOTS_ABSENT_ROUTE",
    "DispatcherUnreadable",
    "ROUTE_CONFLICT_FAULT",
    "DotsServeUnreachable",
    "HybridDecision",
    "HybridLeverError",
    "SERVING_READ_SOURCE",
    "declared_engines",
    "hybrid_mode",
    "resolve_hybrid",
    "resolve_static_hybrid",
]

#: The three lever values, and the ONE enumeration site for them.
HYBRID_MODES = ("on", "off", "auto")

#: The CERTIFIED dots weights root — what the production ``km-ocr-dots`` serve reports today
#: (read live from the gateway 2026-09-20: ``gateway:/model/info -> engine:/v1/models`` ⇒
#: ``dots-studio/dots.mocr``; ``docs/model-mapping.md`` note 7 pins the same string).
#: ``[ocr].hybrid_dots_certified_root`` (km.toml-only) overrides it; :func:`resolve_hybrid`
#: falls back to this constant so DELETING the key cannot silently remove the door — the
#: ``[adjudication].certified_root`` rule, for the same reason.
DEFAULT_DOTS_CERTIFIED_ROOT = "dots-studio/dots.mocr"

#: ``PageText.hybrid_route`` / ``OCRResult.hybrid_route`` on a page transcribed by the
#: incumbent because ``auto`` found no certified dots engine. Deliberately NOT one of
#: ``km.ingest.ocr.HYBRID_FALLBACK_REASONS``: a fallback page is one whose dots layout was
#: UNUSABLE or (plan RUNAWAY R1) a length cut screened degenerate — in every case the engine
#: answered and was read; this page's engine was never asked.
DOTS_ABSENT_ROUTE = "incumbent_dots_absent"

#: The degradation class id AND the audit action — ONE spelling across both surfaces.
DOTS_ABSENT_ACTION = "ingest.hybrid_dots_absent"

#: The closed vocabulary of :attr:`HybridDecision.reason`, in the order the door asks:
#:
#: * ``dots_not_served``      — the dispatcher's engine map does not carry the alias. THE
#:   configuration fact, the same predicate its ``/acquire`` answers 409 on.
#: * ``dots_not_routed``      — the GATEWAY answered and routes the alias nowhere. A second
#:   configuration fact, read one layer down from the dispatcher's, and its own reason: filing
#:   it under "unreadable" would mix a read that SUCCEEDED with a read that failed.
#: * ``dots_root_mismatch``   — served and routed, but the engine reports weights that are not
#:   the certified root. An alias answering is not presence (OI-421).
#: * ``dots_root_unreadable`` — the engine ANSWERED and named no row whose ``id`` is the alias,
#:   or named two (ambiguous). An identity that was asked for and not given is not evidence
#:   about any weights. ⚠ This is NOT the "could not reach the engine" case — that RAISES
#:   (:class:`DotsServeUnreachable`); see the module docstring's MAJOR-1 note.
#:
#: Every member is something the machine was TOLD. Nothing that is a failure to be told
#: anything belongs here.
DOTS_ABSENT_REASONS = (
    "dots_not_served",
    "dots_not_routed",
    "dots_root_mismatch",
    "dots_root_unreadable",
)


class HybridLeverError(ValueError):
    """``[ocr].hybrid_enabled`` is not one of ``true`` / ``false`` / ``"auto"``.

    Loud on purpose. The pre-OI-438 read was ``not ocr_cfg.get("hybrid_enabled", False)``, in
    which EVERY non-empty string is truthy: ``"auto"``, ``"false"`` and a typo alike turned the
    hybrid silently ON. The ``[strata].t1_retire_on_silver`` precedent — a non-boolean lever
    value fails the resolve stage and the probe loudly — is the rule being followed here.
    """


#: Owner ruling R-131-1: the gateway routes the dots alias two DIFFERENT ways (OI-657) — a configuration fault of ours:
#: FREE re-queue + one admin alert per conflict (``km.orchestrator.outage``), never a page or document fault.
ROUTE_CONFLICT_FAULT = "gateway_route_conflict"


class _DoorError(RuntimeError):
    """Shared shape of the door's two raises (plan OUTAGE Row 4).

    ``outage`` is True ONLY at the transport / DOWN raise sites (the read did not answer, or the
    dispatcher declared the engine down) — the door RETRIES those for ``hold_s`` before raising,
    and plan OUTAGE Row 1 classifies the raise as an outage (no attempt charged). The
    configuration forms (an unset URL, a body that is not a dispatcher / gateway answer) keep
    ``outage`` False: immediate, never retried, and charged. ``read`` names which read failed:
    ``dispatcher`` | ``gateway`` | ``engine`` | ``engine_down`` (a structured field, never parsed
    from the text).

    ``config_fault`` names a CONFIGURATION fault of OURS that owner ruling R-131-1 classes as a free
    re-queue + one admin alert (``km.orchestrator.outage``): on this door only :data:`ROUTE_CONFLICT_FAULT`
    (the gateway lists the dots alias with two DIFFERENT routes, OI-657); the set's other member, the converter's
    isolation fault (R-142-75), is raised by ``km.common.soffice``. ``None`` on every other
    form — those keep the charged path. ``facts`` is what the alert records (structured, small).
    """

    outage: bool = False
    read: str | None = None
    config_fault: str | None = None
    facts: dict[str, Any] | None = None

    def __init__(
        self,
        message: str,
        *,
        outage: bool = False,
        read: str | None = None,
        config_fault: str | None = None,
        facts: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.outage = outage
        self.read = read
        self.config_fault = config_fault
        self.facts = facts


class DispatcherUnreadable(_DoorError):
    """The dispatcher could not be asked whether the dots engine is served.

    NOT an absence: "I could not ask" is not "it said no". Raised when ``KM_DISPATCH_URL`` is
    unset under ``auto`` (configuration), when the control plane does not answer (an OUTAGE:
    retried for ``hold_s`` first), and when the body carries no ``engines`` map (OI-276's
    misrouted-URL shape — a 200 from some other server; configuration).
    """


class DotsServeUnreachable(_DoorError):
    """The dots engine is DECLARED served but could not be reached, or is declared ``down``.

    An OUTAGE, and therefore a raise: the job fails loudly instead of transcribing the whole
    document on the incumbent and recording that as a routing DECISION. Round-1 MAJOR-1 is
    exactly this case having been swallowed as ``dots_root_unreadable`` — see the module
    docstring for why the identity read cannot be trusted to fail on its own. Since plan OUTAGE
    Row 4 the outage forms are retried for ``hold_s`` before the raise (an unset base URL and a
    gateway body that is not a ``/model/info`` body stay immediate configuration facts).
    """


@dataclass(frozen=True)
class HybridDecision:
    """The ONE routing decision of an OCR job, and the reading it was taken on.

    Frozen and carried: every later record of the job has to be able to say what the machine
    was told, not merely what it concluded (the ``screen_serve`` MAJOR-2 lesson — a reading
    that exists only in a log line is a reading nobody can re-take).
    """

    #: One of :data:`HYBRID_MODES` — what the LEVER says.
    mode: str
    #: Whether this job takes the hybrid path.
    hybrid_on: bool
    #: True ONLY under ``auto`` with no certified dots engine. A job with ``hybrid_on`` False
    #: because the lever is ``false`` is NOT a dots-absent job and records nothing.
    dots_absent: bool = False
    #: One of :data:`DOTS_ABSENT_REASONS` when :attr:`dots_absent`, else None.
    reason: str | None = None
    dots_model: str = "km-ocr-dots"
    certified_root: str = ""
    #: The engine-reported root the door actually READ ("" when it never asked, None when the
    #: read came back empty or ambiguous).
    read_root: str | None = None
    #: HOW :attr:`read_root` was read. A number whose provenance is not written down is a
    #: number that cannot be re-taken.
    read_source: str = ""

    def detail(self) -> dict[str, Any]:
        """The reading, as the ledger/audit payload records it."""
        return {
            "mode": self.mode,
            "reason": self.reason,
            "dots_model": self.dots_model,
            "certified_root": self.certified_root,
            "read_root": self.read_root,
            "read_source": self.read_source,
        }


def hybrid_mode(toml: dict) -> str:
    """``[ocr].hybrid_enabled`` → ``"on"`` / ``"off"`` / ``"auto"``. Refuses anything else.

    ``bool`` is checked before anything else because ``isinstance(True, int)`` is True and a
    bare ``1`` must NOT read as ``on``: the lever is a tri-state, and a value the author did
    not mean is exactly the class of bug this function exists to stop being silent.
    """
    raw = (toml.get("ocr") or {}).get("hybrid_enabled", False)
    if isinstance(raw, bool):
        return "on" if raw else "off"
    if isinstance(raw, str) and raw.strip().lower() == "auto":
        return "auto"
    raise HybridLeverError(
        f'[ocr].hybrid_enabled must be true, false or "auto" — got {raw!r}. '
        "A non-boolean value used to be TRUTHY here and silently enabled the hybrid "
        "(OI-438); it now refuses."
    )


def resolve_static_hybrid(toml: dict) -> HybridDecision:
    """The lever's decision WITHOUT touching the plane — and a REFUSAL on ``auto``.

    The per-page entry point (``km.ingest.ocr.transcribe_page``) uses this when no decision was
    handed down. ``auto`` cannot be resolved there: it needs the dispatcher read, which belongs
    once per JOB, not once per page. Refusing is the fail-loud direction — the alternative is
    the pre-OI-438 truthiness read, under which the string ``"auto"`` silently meant ON.
    """
    mode = hybrid_mode(toml)
    if mode == "auto":
        raise HybridLeverError(
            '[ocr].hybrid_enabled = "auto" must be resolved ONCE per OCR job '
            "(km.ingest.ocr_hybrid.resolve_hybrid, called by km.ingest.ocr.ocr_document) and "
            "passed down; transcribe_page cannot ask the dispatcher per page."
        )
    return HybridDecision(
        mode=mode,
        hybrid_on=(mode == "on"),
        dots_model=str((toml.get("ocr") or {}).get("hybrid_dots_model", "km-ocr-dots")),
    )


def declared_engines(dispatch_url: str | None, *, get: Any = None, timeout_s: float = 5.0) -> dict:
    """``{engine: row}`` — the dispatcher's engine map for the CURRENT phase, read-only.

    The same map ``POST /acquire`` answers 409 ``engine not served`` from
    (``server.py``: ``if model not in dc.engines``), read through ``GET /status`` so the probe
    costs no slot and cannot long-poll. Raises :class:`DispatcherUnreadable` on anything that
    is not a dispatcher answering — never returns an empty map as if it were a declaration.
    """
    if not dispatch_url:
        raise DispatcherUnreadable(
            '[ocr].hybrid_enabled = "auto" needs KM_DISPATCH_URL: the routing follows what the '
            "dispatcher declares served, and an unset URL declares nothing."
        )
    from km.dispatch.client import control_root

    url = control_root(str(dispatch_url)) + "/status"
    fetch = get or (lambda u, **kw: _http_get_json(u, **kw))
    try:
        body = fetch(url, timeout_s=timeout_s)
    except Exception as exc:  # noqa: BLE001 — turned into the named refusal on the next line
        raise DispatcherUnreadable(
            f"km-dispatch did not answer {url}: {exc}", outage=True, read="dispatcher"
        ) from exc
    engines = body.get("engines") if isinstance(body, dict) else None
    if not isinstance(engines, dict):
        raise DispatcherUnreadable(
            f"{url} answered something that is not a km-dispatch /status body "
            f"(no `engines` map): {type(body).__name__}. A misrouted KM_DISPATCH_URL (OI-276) "
            "declares nothing about which engines are served."
        )
    return engines


def _http_get_json(url: str, *, timeout_s: float, api_key: str | None = None) -> Any:
    """One GET, JSON, RAISING. Unlike ``serving.http_get_json`` this one does not swallow:
    every caller here exists because an unanswered read is an OUTAGE, not a reading.

    ``api_key`` is sent ONLY to the gateway's ``/model/info`` (the engine's own ``/v1/models``
    is reached directly on the model host and wants no bearer) — the caller decides, not a
    header that leaks onto whatever URL is next.
    """
    import httpx

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    r = httpx.get(url, headers=headers, timeout=timeout_s)
    r.raise_for_status()
    return r.json()


def _raising_get(api_key: str | None, timeout_s: float) -> Any:
    """The ``get`` seam handed to ``km.common.serving``'s two readers, with the SWALLOW REMOVED.

    ``serving`` documents its own readers as never raising — an unreadable identity is a
    recorded absence there, which is right for its other callers (a pin, a prompt resolution).
    It is wrong here: this door's whole job is to tell "the plane told me no" from "the plane
    did not answer", and a reader that returns ``[]`` for both cannot. Injecting the seam keeps
    ``serving``'s contract untouched for everyone else (round-1 MAJOR-1 fold (a)).
    """
    from km.common import serving

    def get(url: str, **_kw: Any) -> Any:
        key = api_key if str(url).endswith(serving.MODEL_INFO_PATH) else None
        return _http_get_json(str(url), timeout_s=timeout_s, api_key=key)

    return get


#: OI-1320: where the door's dots root comes from (``HybridDecision.read_source``): the owner's statement.
STATED_READ_SOURCE = "stated: the endpoint -> model record (km.common.modelmap.stated; R-147-264)"


def _stated_roots(toml: dict, dots_model: str) -> list[str]:
    """``[root]`` the record states for ``dots_model``, or ``[]`` (no entry). No engine and no gateway is read."""
    from km.common import modelmap

    model = modelmap.stated(dots_model, config=toml).model
    return [model] if model else []


#: Which failed read opens which orchestrator-side outage key (plan OUTAGE Row 3 (d)): the two the
#: dispatcher cannot see itself. A DOWN declaration is the dispatcher's own episode; an engine
#: ``/v1/models`` failure is host-direct and has no Row 3 (d) key.
_OUTAGE_NOTIFY_KIND = {"dispatcher": "dispatcher", "gateway": "gateway"}


def _now() -> float:
    """The door's hold clock (a seam: the tests drive a fake one). CLIENT-side, monotonic."""
    return time.monotonic()


def _hold_wait(step_s: float) -> None:
    """Every door sleep (a seam): the worker-stop-abortable wait ``/acquire`` uses, so a SIGTERM
    during a door hold takes the FREE path (plan OUTAGE Row 4)."""
    from km.orchestrator import stop

    stop.hold_wait(step_s, "ocr door")


def resolve_hybrid(
    toml: dict,
    *,
    dispatch_url: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    get: Any = None,
    timeout_s: float = 5.0,
    dctx: Any = None,
) -> HybridDecision:
    """THE once-per-job routing decision; under ``auto`` the door HOLDS through an outage.

    Plan OUTAGE Row 4 (ocrpage Row 4 carried; R-122-8/9/21): an OUTAGE-form failure of the door
    (``outage`` True on the raise: the dispatcher ``/status`` read, the gateway ``/model/info``
    read or the engine ``/v1/models`` read did not answer, or the dispatcher declares the dots
    engine DOWN) is retried — beat, sleep the dispatch ladder (its last step repeating, clamped
    to the time left), re-read the WHOLE door — until ``hold_s`` of continuous failure on the
    door's own client clock; the read AT the deadline is the last, and if it still fails today's
    exception is raised. ``hold_s`` and the ladder come ONLY through
    ``km.dispatch.client.load_params(toml)``. Configuration facts and answers (the four absence
    reasons, an unset URL, a body that is not a dispatcher / gateway answer) are immediate: zero
    sleeps. One WARNING per retry episode. The whole door is registered as HOLDING in
    ``km.orchestrator.stop`` and every sleep is its abortable wait, so a SIGTERM during a door
    hold re-queues the job free (no forward is ever in flight here). ``dctx`` is the job's
    ``DispatchContext`` (``beat()`` before every sleep; ``outage(kind, facts)`` once per kind when
    ``len(ladder) + 1`` reads have failed — kinds ``dispatcher`` / ``gateway``, plan Row 3 (d)).

    The hold is for a JOB only (``km.dispatch.client.job_bound(dctx)``, branch review MAJOR-1): with
    no ``dctx`` the door is today's single pass — the first unanswered read raises.
    """
    from km.dispatch.client import hold_step, job_bound, load_params

    if hybrid_mode(toml) != "auto" or not job_bound(dctx):
        return _resolve_door(
            toml,
            dispatch_url=dispatch_url,
            base_url=base_url,
            api_key=api_key,
            get=get,
            timeout_s=timeout_s,
        )
    from km.orchestrator import stop

    params = load_params(toml)
    ladder, hold_s = params.backoff_s, params.hold_s
    first_fail: float | None = None
    failures = 0
    noted: set[str] = set()
    with stop.holding("ocr door"):
        while True:
            try:
                decision = _resolve_door(
                    toml,
                    dispatch_url=dispatch_url,
                    base_url=base_url,
                    api_key=api_key,
                    get=get,
                    timeout_s=timeout_s,
                )
                if decision.reason != "dots_not_served":
                    # Every other answer READ the gateway's route table and found no conflict for the
                    # dots alias: tell the job's context so a R-131-1 conflict alert closes (owner-
                    # thread only, never fatal — DispatchContext.config_ok's guard).
                    dctx.config_ok(ROUTE_CONFLICT_FAULT)
                return decision
            except (DispatcherUnreadable, DotsServeUnreachable) as exc:
                if not exc.outage:
                    raise  # a configuration fact: immediate, as before Row 4
                now = _now()
                if first_fail is None:
                    first_fail = now
                    logger.warning(
                        "hybrid auto: the OCR door's %s read failed (%s: %s) — HOLDING up to "
                        "%.0fs for it to answer (plan OUTAGE Row 4), not failing the job",
                        exc.read,
                        type(exc).__name__,
                        exc,
                        hold_s,
                    )
                failures += 1
                waited = now - first_fail
                kind = _OUTAGE_NOTIFY_KIND.get(exc.read or "")
                if kind is not None and kind not in noted and failures >= len(ladder) + 1:
                    noted.add(kind)
                    dctx.outage(
                        kind,
                        {
                            "where": "ocr door",
                            "read": exc.read,
                            "error": type(exc).__name__,
                            "waited_s": waited,
                            "attempts": failures,
                        },
                    )
                if waited >= hold_s:
                    logger.warning(
                        "hybrid auto: the OCR door's %s read still fails after %.0fs (>= hold_s "
                        "%.0fs, %d reads) — raising %s",
                        exc.read,
                        waited,
                        hold_s,
                        failures,
                        type(exc).__name__,
                    )
                    raise
                step = hold_step(ladder, failures)
                dctx.beat()
                _hold_wait(min(step, hold_s - waited))


def _resolve_door(
    toml: dict,
    *,
    dispatch_url: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    get: Any = None,
    timeout_s: float = 5.0,
) -> HybridDecision:
    """ONE pass of the routing decision. Asks the plane ONLY under ``auto``.

    ``get`` is the single injection seam the tests use (it stands in for both machine reads —
    the dispatcher's ``/status`` and the gateway→engine pair); production passes None and each
    reader uses its own httpx.

    Under ``true``/``false`` this touches nothing: no dispatcher read, no gateway read, no new
    failure mode — the static values keep their exact current behaviour, which is what makes
    ``auto`` a pure addition to a working configuration.
    """
    mode = hybrid_mode(toml)
    ocr_cfg = dict(toml.get("ocr") or {})
    dots_model = str(ocr_cfg.get("hybrid_dots_model", "km-ocr-dots"))
    if mode != "auto":
        return HybridDecision(mode=mode, hybrid_on=(mode == "on"), dots_model=dots_model)

    certified = str(ocr_cfg.get("hybrid_dots_certified_root") or DEFAULT_DOTS_CERTIFIED_ROOT)
    base = HybridDecision(
        mode="auto",
        hybrid_on=False,
        dots_model=dots_model,
        certified_root=certified,
        read_source=STATED_READ_SOURCE,
    )

    engines = declared_engines(dispatch_url, get=get, timeout_s=timeout_s)
    if dots_model not in engines:
        # THE configuration fact — the predicate the dispatcher answers 409 on.
        logger.warning(
            "hybrid auto: km-dispatch does not serve %r in this phase (engines: %s) — this OCR "
            "job runs the INCUMBENT km-ocr and every page is marked %s",
            dots_model,
            ", ".join(sorted(engines)),
            DOTS_ABSENT_ROUTE,
        )
        return _absent(base, "dots_not_served", None)
    if bool((engines.get(dots_model) or {}).get("down")):
        # The dispatcher's OWN outage declaration (it flips after three failed forwards), not a
        # configuration fact — so it RAISES rather than routing a whole document to the
        # incumbent and recording that as a decision (round-1 MAJOR-1 fold (b)). Checked BEFORE
        # the identity read: there is no point asking a down engine who it is.
        raise DotsServeUnreachable(
            f"km-dispatch declares {dots_model!r} DOWN. That is an OUTAGE, not a configuration "
            "fact: this job fails rather than transcribing the document on the incumbent and "
            "recording it as a routing decision. Re-serve the engine, or set [ocr].hybrid_enabled "
            "= false if the incumbent-only corpus is what you want.",
            outage=True,
            read="engine_down",
        )

    # ⚠ The gateway read below is composed from `km.common.serving` with a RAISING fetch of our
    # own: its module-level readers swallow transport to `None`/`[]`, which is right for a pin
    # and wrong for a door (MAJOR-1). The gateway read tells us the alias is ROUTED; what it
    # serves is the owner's statement (below). No engine host is read (OI-1320, R-147-263).
    raising = get if get is not None else _raising_get(api_key, timeout_s)
    routes = _gateway_routes(base_url, api_key, raising, timeout_s, dots_model)
    route = routes.get(dots_model)
    api_base = route.api_base if route is not None else None
    if route is None or not api_base:
        # The gateway ANSWERED and routes the alias nowhere — a second configuration fact, one
        # layer below the dispatcher's, and it gets its own reason.
        logger.warning(
            "hybrid auto: the gateway routes %r nowhere (aliases: %s) — this OCR job runs the "
            "incumbent km-ocr and every page is marked %s",
            dots_model,
            ", ".join(sorted(routes)) or "none",
            DOTS_ABSENT_ROUTE,
        )
        return _absent(base, "dots_not_routed", None)
    # OI-1320 (owner R-147-263 / R-147-264): the dots WEIGHTS are the owner's STATEMENT — the endpoint -> model
    # record's entry (``km models state``), never a read of the engine host (which a tunnel or a firewall may hide).
    # The gateway read above still says the alias is ROUTED; the record says WHAT it serves. No entry is not
    # presence: the incumbent runs and every page is marked (the absence is audited per job, never silent).
    roots = _stated_roots(toml, dots_model)
    if len(roots) != 1:
        # The record states no model for the alias (OI-1320: no engine is asked). The spec's
        # "unreadable or ambiguous" case, and the only one that still reads as absence.
        logger.warning(
            "hybrid auto: %r is routed to %s but the endpoint -> model record states no model for it (%s) — NOT "
            "presence; this OCR job runs the incumbent km-ocr. State it: km models state --alias %s --model <root>",
            dots_model,
            api_base,
            STATED_READ_SOURCE,
            dots_model,
        )
        return _absent(base, "dots_root_unreadable", None)
    root = roots[0]
    if root != certified:
        logger.warning(
            "hybrid auto: %r is served but its STATED weights are %r, not the certified "
            "%r ([ocr].hybrid_dots_certified_root) — an alias answering is not presence "
            "(OI-421); this OCR job runs the incumbent km-ocr",
            dots_model,
            root,
            certified,
        )
        return _absent(base, "dots_root_mismatch", root)
    return HybridDecision(
        mode="auto",
        hybrid_on=True,
        dots_model=dots_model,
        certified_root=certified,
        read_root=root,
        read_source=STATED_READ_SOURCE,
    )


def _gateway_routes(
    base_url: str | None, api_key: str | None, raising: Any, timeout_s: float, dots_model: str
) -> dict[str, GatewayRoute]:
    """``{alias: GatewayRoute(api_base, served_name)}`` from the gateway, with the two "never
    asked" holes closed.

    ``serving.gateway_alias_engines`` is forgiving by design — it returns ``{}`` without
    fetching when ``base_url`` is falsy, and it iterates whatever body it is handed, so a
    string or a list yields ``{}`` too. Both were read by the door as the CONFIGURATION fact
    ``dots_not_routed`` (round-2 N1/N2), which is the swallowed-outage shape again in
    miniature: an absence reason must be something the machine was TOLD, and "{}" from a
    gateway nobody asked, or from a body nobody could parse, is not.

    So the fetch happens HERE, once, validated, and the body is then handed to
    ``gateway_alias_engines`` through its own ``get`` seam — the row parsing stays in one
    place rather than being copied. A dict carrying a ``data`` LIST is the shape the LiteLLM
    gateway answers with (verified live); a bare list is refused too, deliberately: this
    project's gateway does not send one, and accepting an unexpected shape is how a proxy's
    HTML page gets read as a routing table.
    """
    if not base_url:
        raise DotsServeUnreachable(
            '[ocr].hybrid_enabled = "auto" needs KM_LLM_BASE_URL: the presence of '
            f"{dots_model!r} is read from the gateway's {MODEL_INFO_PATH}, and an unset base "
            "URL means the gateway was never asked — which is not evidence that it routes the "
            "alias nowhere."
        )
    root = str(base_url).rstrip("/")
    if root.endswith("/v1"):
        root = root[: -len("/v1")]
    url = root + MODEL_INFO_PATH
    try:
        body = raising(url)
    except Exception as exc:  # noqa: BLE001 — named here; the gateway is the shared path
        raise DotsServeUnreachable(
            f"the LiteLLM gateway's {MODEL_INFO_PATH} could not be read ({exc}), so the serve "
            f"behind {dots_model!r} is unknown. An outage, not an absence.",
            outage=True,
            read="gateway",
        ) from exc
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        raise DotsServeUnreachable(
            f"{url} answered something that is not a LiteLLM {MODEL_INFO_PATH} body (expected "
            f"a mapping carrying a `data` list, got {type(body).__name__}). A 200 from some "
            "other server routes nothing and declares nothing — a misrouted KM_LLM_BASE_URL is "
            "an outage, not an absence."
        )
    # OI-657: the shared route reader leaves an alias routed two DIFFERENT ways out of its table
    # (ambiguous = unread), which this door would otherwise file as the configuration fact
    # `dots_not_routed` — false, the gateway DID route it. Name it instead: a configuration raise
    # (immediate, never retried), and no engine is asked which of the two it is.
    conflict = route_conflicts_from_model_info(body).get(dots_model)
    if conflict:
        raise DotsServeUnreachable(
            f"the LiteLLM gateway's {MODEL_INFO_PATH} routes {dots_model!r} to "
            f"{len(conflict)} DIFFERENT (api_base, served_name) rows "
            f"{[tuple(r) for r in conflict]}, so which engine serves it is ambiguous (OI-657). "
            "A configuration fault of OURS (owner R-131-1): the job re-queues FREE and the admin is "
            "notified once; fix the gateway's route table.",
            read="gateway",
            config_fault=ROUTE_CONFLICT_FAULT,
            facts={"alias": dots_model, "routes": [list(r) for r in conflict]},
        )
    return gateway_alias_routes(base_url, api_key, get=lambda _url: body, timeout_s=timeout_s)


def _absent(base: HybridDecision, reason: str, read_root: str | None) -> HybridDecision:
    import dataclasses

    assert reason in DOTS_ABSENT_REASONS, reason
    return dataclasses.replace(base, dots_absent=True, reason=reason, read_root=read_root)
