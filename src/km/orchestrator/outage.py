"""The stage-failure classifier and the no-penalty re-queue's helpers (plan OUTAGE Rows 1-2, Row 3 (d)).

Owner rulings R-122-8 / 9 / 21 / 22 (eval/reports/session-122/owner-rulings.txt): a failure caused ONLY by engine
unavailability, and every timeout, re-queues the job with its attempts UNCHANGED (no charge, no attempt limit, no time
limit; the admin is notified once per outage); content and configuration failures still use up attempts — EXCEPT a
ruled configuration fault of OURS (owner R-131-1, eval/reports/session-131/owner-rulings.txt: the gateway route conflict
behind the OCR door; owner R-142-75, eval/reports/session-142/owner-rulings.txt at records commit adfe246a3, line 528:
converter isolation unavailable), which is :attr:`Verdict.CONFIG`: free, paced at ``hold_s``, one alert per fault
(``config_key``).

:func:`classify` decides which, by the TYPE of the exception that failed the attempt (``isinstance`` on the TOP-LEVEL
exception only — the cause chain is NOT walked: ``EmbedInputTooLong`` is raised FROM an HTTP 400 and must stay
CHARGED) plus the dispatcher STATE the raise carries (a door error's ``outage`` attribute; the dispatcher's
``X-KM-Forward-Error`` / ``X-KM-Engine-State`` response headers, plan Row 3 (c), set by km-dispatch on every forwarded
response since lane OUT-B — a 5xx WITHOUT them, e.g. from an older dispatcher, stays CHARGED). Deny by default: anything not named is CHARGED, and so is any error
raised while classifying. ``tests/unit/orchestrator/test_outage_classify.py`` walks every exception class defined under
``src/km`` and every httpx exception and FAILS on a class with no explicit row there — a new exception class forces a
decision.

:func:`requeue_delay` is the r6 cadence rule (Row 2): a free re-queue's ``run_after`` delay, decided by dispatcher state
at re-queue time — never a charge, never a budget shrink, only the cadence moves.

:func:`write_outage_alert` is Row 3 (d)'s orchestrator-side writer for the outages the dispatcher cannot see itself (it is
the thing that is down, or the OCR door's gateway read failed): one ``health.alert`` per key while it is open, on its OWN
short transaction under an advisory lock — never inside a stage transaction, never fatal.
"""

from __future__ import annotations

import enum
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import httpx

from km.common.logsafe import exc_shape
from km.common.search_header import MIXED_INDEX_FAULT, MixedSearchIndex
from km.common.soffice import ISOLATION_FAULT, ConverterIsolationUnavailable
from km.dispatch.client import (
    ClientAborted,
    DispatcherUnavailable,
    DispatchGroupDown,
    DispatchParams,
)
from km.graph.errors import ServeRootUnreadable
from km.ingest.ocr_hybrid import ROUTE_CONFLICT_FAULT, DispatcherUnreadable, DotsServeUnreachable
from km.orchestrator.stop import WorkerStopping
from km.synth.types import SubjectLocked

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

log = logging.getLogger(__name__)


class Verdict(enum.StrEnum):
    OUTAGE = "outage"
    TIMEOUT = "timeout"
    #: Owner ruling R-131-1: a CONFIGURATION fault of OURS (the R-122-21 "our value is wrong" class) — re-queued FREE
    #: through the same arm as OUTAGE / TIMEOUT, paced at ``hold_s``, one admin alert per fault (:func:`config_key`).
    CONFIG = "config"
    CHARGED = "charged"


#: Row 3 (c)'s response headers (km-dispatch sets them on every forwarded response, lane OUT-B): the dispatcher's OWN 502 (it could
#: not reach the gateway) names the httpx type here, and every forwarded response carries the engine state as it stood
#: AFTER the dispatcher noted the forward's result.
FORWARD_ERROR_HEADER = "x-km-forward-error"
ENGINE_STATE_HEADER = "x-km-engine-state"
#: OI-1323 (c2): km-dispatch's ROUTE-TRANSIENT mark (a failed call recovered on a retry within W_t on this engine): a
#: final 5xx under it is a transient route failure, never this request's — OUTAGE (free, R-122-8). Spelled here, not
#: imported (km.dispatch.route_watch.ROUTE_TRANSIENT_HEADER; pinned equal by the OI-1323 tests).
ROUTE_TRANSIENT_HEADER = "x-km-route-transient"

#: The outage classes by type alone (the dispatcher could not admit / could not be reached; the worker stopped while the
#: job only HELD — no forward in flight, plan Row 4).
_OUTAGE_TYPES: tuple[type[BaseException], ...] = (
    DispatchGroupDown,
    DispatcherUnavailable,
    WorkerStopping,
    # The forward goes to the LOCAL km-dispatch: these are dispatcher restarts / dropped connections (the E-final
    # extract RemoteProtocolError rows, all absorbed by the client's retries).
    httpx.NetworkError,
    httpx.RemoteProtocolError,
    # K3 lane L3a, choice 17 as ruled (D-2306): the link stage's door could not read the engine-reported root
    # ("could not ask"): nothing was decided; the serve, not the job, is at fault.
    ServeRootUnreadable,
    # OI-1340 / OI-1345 (REVIEW-OPUS-r1 M1): our OWN client refused a new call because the job's calls were cancelled
    # (a worker stop, a lost fence, a failed attempt) — nothing about the item; never a charge.
    ClientAborted,
    # OI-1339: the page's subject is held by another transaction (a link commit): a wait, nothing about the item.
    SubjectLocked,
)

#: OI-1340 / OI-1345: the dispatcher answers 499 when the CLIENT ended the forward (a /release cancel or a
#: disconnect, km.dispatch.forward) — our own act, never the item's: free, like the cancel that caused it. Only a 499
#: the client marked as answering its OWN cancel (``km_own_cancel``, km.common.llm._raise_for_status) is free
#: (REVIEW-OPUS-r2 n2): free re-queues are uncapped by design (R-122-8), so an upstream 499 passed through stays
#: charged.
CLIENT_CANCELLED_STATUS = 499

#: The two OCR-door errors: an OUTAGE only when the raise site marked them ``outage=True`` (the transport / DOWN forms,
#: plan Row 4); the configuration forms keep ``outage`` False and stay CHARGED — EXCEPT a ruled configuration fault of
#: ours (``config_fault`` in :data:`CONFIG_FAULTS`, owner R-131-1: the gateway route conflict), which is CONFIG (free).
_DOOR_TYPES: tuple[type[BaseException], ...] = (DispatcherUnreadable, DotsServeUnreachable)
#: Owner R-142-75: the converter's isolation refusal (``km.common.soffice``) — CONFIG when its ``config_fault`` is in
#: :data:`CONFIG_FAULTS`, else CHARGED. Its parent ``ConverterUnavailable`` (no ``soffice``) is not named: CHARGED.
#: OI-1156 (R-147-344): ``MixedSearchIndex``, the configured search header differs from the stored index's: CONFIG too.
_HOST_CONFIG_TYPES: tuple[type[BaseException], ...] = (
    ConverterIsolationUnavailable,
    MixedSearchIndex,
)
#: The closed set of ruled configuration faults (deny by default: any other marker stays CHARGED).
CONFIG_FAULTS: frozenset[str] = frozenset(
    {ROUTE_CONFLICT_FAULT, ISOLATION_FAULT, MIXED_INDEX_FAULT}
)
#: OI-615 r1 MAJOR-1 (controller ruling under R-122-21/29, R-131-1 and R-136-56's "a transport/admission error still
#: fails the job"): the visual embedder refused a crop SMALL enough to provably fit its window — a configuration fault
#: of ours, never an image fault. Written by ``km.ingest.embed`` (its own transaction, before the job fails).
VISUAL_SMALL_IMAGE_FAULT = "visual_embed_refuses_small_image"
#: Configuration faults that OPEN / CLOSE an ``orchestrator.config:<fault>`` key on the admin alert stream but are NOT
#: free: the raising job stays CHARGED and fails loudly (``_config_fault`` reads :data:`CONFIG_FAULTS` only, so no
#: re-queue semantics change). Deny by default, like :data:`CONFIG_FAULTS`.
ALERT_ONLY_CONFIG_FAULTS: frozenset[str] = frozenset({VISUAL_SMALL_IMAGE_FAULT})
#: The alert stream's ``detail`` per configuration fault (the route conflict's text is the R-131-1 original).
_CONFIG_DETAIL: dict[str, str] = {
    ROUTE_CONFLICT_FAULT: (
        "configuration fault of ours ({what}): the LiteLLM gateway routes an alias two DIFFERENT ways "
        "(OI-657), so the affected OCR jobs re-queue FREE, attempts unchanged — never a page or document "
        "fault (owner R-131-1). Fix the gateway's route table; the first OCR door pass that reads a "
        "conflict-free table closes this key."
    ),
    ISOLATION_FAULT: (
        "configuration fault of ours ({what}): the document converter cannot create its empty network namespace "
        "on this host (OI-915: `unshare` missing or not executable, user namespaces refused, or the namespace "
        "probe fails), so LibreOffice is NOT started and the affected identify jobs re-queue FREE, attempts "
        "unchanged, paced at hold_s — never a document fault (owner R-142-75, R-131-1's set). Fix the host "
        '(`km status` line "converter network isolation", as seen from the worker unit); the first conversion '
        "started inside the namespace (or, after a LibreOffice timeout, a sound namespace probe) closes this key."
    ),
    MIXED_INDEX_FAULT: (
        "configuration fault of ours ({what}): km.toml [search_header] is not what the stored search index was made "
        "with (OI-1156), so no document is embedded and the affected embed jobs re-queue FREE, attempts unchanged — "
        'never a document fault. `km status` line "search header" names both sides. Set km.toml back and restart the '
        "embed workers, or start from an empty index; the first embed job that finds them equal closes this key."
    ),
    VISUAL_SMALL_IMAGE_FAULT: (
        "configuration fault of ours ({what}): the visual embedder answered HTTP 400 for a figure crop small "
        "enough to provably fit its window (OI-615 r1), so the refusal is not a size fault — e.g. an unsupported "
        "`dimensions`, or the wrong served model behind the alias after a re-serve. The embed job FAILS (charged, "
        "the pre-OI-615 loud path) instead of skipping image vectors. Fix the visual serve / its gateway route; the "
        "first embed job whose image call succeeds closes this key."
    ),
}


def _config_fault(exc: BaseException) -> str | None:
    fault = getattr(exc, "config_fault", None)
    return fault if isinstance(fault, str) and fault in CONFIG_FAULTS else None


def _classify(exc: BaseException) -> Verdict:
    if isinstance(exc, _OUTAGE_TYPES):
        return Verdict.OUTAGE
    if isinstance(exc, _DOOR_TYPES):
        if getattr(exc, "outage", False) is True:
            return Verdict.OUTAGE
        return Verdict.CONFIG if _config_fault(exc) is not None else Verdict.CHARGED
    if isinstance(exc, _HOST_CONFIG_TYPES):
        return Verdict.CONFIG if _config_fault(exc) is not None else Verdict.CHARGED
    if isinstance(exc, httpx.TimeoutException):
        # Read / Write / Connect / Pool — plan timeout's derived expiry is an ORDINARY ReadTimeout carrying
        # .km_derived / .km_deadline (no subclass exists).
        return Verdict.TIMEOUT
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 408:  # the gateway's own timeout
            return Verdict.TIMEOUT
        # 429, under the dispatcher: the gateway's cooldown of a failing engine (the client waited
        # hold_s). Unconditional — a dark client too; inert in production (workers demand the
        # dispatcher at start-up). Review NIT-3.
        if code == 429:
            return Verdict.OUTAGE
        if code == CLIENT_CANCELLED_STATUS and getattr(exc, "km_own_cancel", False) is True:
            return Verdict.OUTAGE
        if code >= 500:
            headers = exc.response.headers
            if headers.get(FORWARD_ERROR_HEADER) or headers.get(ENGINE_STATE_HEADER) == "down":
                return Verdict.OUTAGE
            if headers.get(ROUTE_TRANSIENT_HEADER) == "open":  # OI-1323 (c2)
                return Verdict.OUTAGE
            return (
                Verdict.CHARGED
            )  # the dispatcher said the engine is UP (or no dispatcher): about THIS request
        return (
            Verdict.CHARGED
        )  # 4xx: 400/413/422 content, 401/403/404 configuration, a second 428 contract fault
    return Verdict.CHARGED


def classify(exc: BaseException) -> Verdict:
    """OUTAGE | TIMEOUT | CHARGED for the exception that failed an attempt. Pure; NEVER raises (any internal error ->
    CHARGED, i.e. today's behaviour)."""
    try:
        return _classify(exc)
    except Exception:  # noqa: BLE001 — a classifier error must fall back to today's charge, never fail the arm
        log.warning(
            "outage.classify: classifying %s raised; CHARGED (today's behaviour)",
            type(exc).__name__,
        )
        return Verdict.CHARGED


def is_free(exc: BaseException) -> bool:
    """True when the failure re-queues WITHOUT a charge (OUTAGE, TIMEOUT or CONFIG)."""
    return classify(exc) is not Verdict.CHARGED


# ---------------------------------------------------------------------------------------------------------------------
# Row 2 — the re-queue cadence (r6, Fable s123 MINOR-5)
# ---------------------------------------------------------------------------------------------------------------------

#: The breach suspect plan timeout stamps on a call whose budget cannot fit the gateway's timeout at the current rate.
CEILING_SUSPECT = "gateway_timeout_below_budget_at_rate"


def _breach_view(exc: BaseException) -> dict | None:
    try:
        from km.common.deadline import breach_view

        return breach_view(exc)
    except Exception:  # noqa: BLE001 — an unreadable breach is "not a read-deadline breach"
        return None


def _header_engine_state(exc: BaseException) -> bool | None:
    """down -> True, up -> False, absent -> None (a ReadTimeout has no response)."""
    if not isinstance(exc, httpx.HTTPStatusError):
        return None
    state = exc.response.headers.get(ENGINE_STATE_HEADER)
    if state == "down":
        return True
    if state == "up":
        return False
    return None


def requeue_delay(
    exc: BaseException,
    verdict: Verdict,
    params: DispatchParams,
    engine_down: Callable[[str], bool | None],
) -> tuple[float, str]:
    """``(run_after delay seconds, why)`` for a FREE re-queue — first match wins:

    1. OUTAGE, and a TIMEOUT that is NOT a read-deadline breach (Write / Connect / Pool, the socket to the LOCAL
       km-dispatch) -> the dispatch ladder's first step (the next claim's HOLD paces a long outage);
    2. a ceiling-bound breach (it cannot fit the gateway at the current rate until the owner raises it) -> ``hold_s``;
    3. a read-deadline breach (a ReadTimeout carrying ``.km_deadline``, or a 408) on engine E: E's state from the
       response's ``X-KM-Engine-State`` when present, else ``engine_down(E)`` (one bounded dispatcher ``/status`` read
       the caller makes BEFORE its transaction) — DOWN -> ladder[0], UP -> ``hold_s`` (no hold paces a live engine);
    4. the engine unknown (observe mode), or its state unreadable -> ladder[0] (never a guess toward the slower cadence).

    ``hold_s`` and the ladder come only through ``km.dispatch.client.load_params``. Never raises (-> ladder[0])."""
    ladder0 = float(params.backoff_s[0]) if params.backoff_s else 0.0
    try:
        if verdict is Verdict.OUTAGE:
            return ladder0, "outage"
        if verdict is Verdict.CONFIG:
            # R-131-1: nothing changes until the owner fixes the configuration — the ceiling-bound pace (rule 2).
            return float(params.hold_s), "configuration"
        view = _breach_view(exc)
        if view is None:
            return ladder0, "timeout_not_read_deadline"
        if view.get("suspect") == CEILING_SUSPECT:
            return float(params.hold_s), "ceiling_bound"
        engine = view.get("engine")
        if not engine:
            return ladder0, "engine_unknown"
        down = _header_engine_state(exc)
        source = "header"
        if down is None:
            down = engine_down(str(engine))
            source = "status"
        if down is None:
            return ladder0, "engine_state_unreadable"
        if down:
            return ladder0, f"engine_down({source})"
        return float(params.hold_s), f"engine_up({source})"
    except Exception:  # noqa: BLE001 — the cadence must never fail the arm
        return ladder0, "cadence_error"


def needs_engine_state(exc: BaseException, verdict: Verdict) -> str | None:
    """The engine whose ``/status`` state :func:`requeue_delay` will ask for, or None when it will not ask — so the
    caller makes the bounded read only when the rule needs it (rule 3 without a header)."""
    if verdict is not Verdict.TIMEOUT:
        return None
    view = _breach_view(exc)
    if view is None or view.get("suspect") == CEILING_SUSPECT or not view.get("engine"):
        return None
    if _header_engine_state(exc) is not None:
        return None
    return str(view["engine"])


#: The bounded dispatcher ``/status`` read of rule 3 (r6: connect 2 s, read 5 s).
STATUS_TIMEOUT = httpx.Timeout(connect=2.0, read=5.0, write=5.0, pool=2.0)


def read_engine_down(dispatch_url: str | None, engine: str) -> bool | None:
    """``engines[engine]["down"]`` from ONE bounded ``GET <dispatch root>/status``; None when unreadable / absent.

    A dispatcher read, not an inference-engine call (R-118-26 concerns engines). Never raises."""
    if not dispatch_url:
        return None
    try:
        from km.dispatch.client import control_root

        resp = httpx.get(control_root(dispatch_url) + "/status", timeout=STATUS_TIMEOUT)
        if resp.status_code != 200:
            return None
        body = resp.json()
        entry = (body.get("engines") or {}).get(engine) if isinstance(body, dict) else None
        if not isinstance(entry, dict) or not isinstance(entry.get("down"), bool):
            return None
        return bool(entry["down"])
    except Exception:  # noqa: BLE001 — unreadable -> rule 4
        return None


# ---------------------------------------------------------------------------------------------------------------------
# Row 3 (d) — the orchestrator-side alert for outages the dispatcher cannot see
# ---------------------------------------------------------------------------------------------------------------------

OUTAGE_KEY_PREFIX = "orchestrator.outage:"
CLIENT_POOL_KEY = "orchestrator.timeout_config:client_pool"
#: Owner R-131-1: one key per ruled configuration fault, opened by the free-re-queue arm's backstop and CLOSED by the
#: first job-bound door pass that reads the configuration sound (:func:`clear_config_alert`).
CONFIG_KEY_PREFIX = "orchestrator.config:"
#: The two kinds the DispatchContext.on_outage callback and the door name (km.ingest.ocr_hybrid._OUTAGE_NOTIFY_KIND).
OUTAGE_KINDS = ("dispatcher", "gateway")


def outage_key(kind: str) -> str | None:
    return f"{OUTAGE_KEY_PREFIX}{kind}" if kind in OUTAGE_KINDS else None


def config_key(fault: str) -> str | None:
    return (
        f"{CONFIG_KEY_PREFIX}{fault}"
        if fault in CONFIG_FAULTS or fault in ALERT_ONLY_CONFIG_FAULTS
        else None
    )


def alert_key_for(exc: BaseException) -> str | None:
    """The Row 3 (d) key an exception that reached the outage arm opens (the arm's backstop call), or None.

    ``DispatcherUnavailable`` -> the dispatcher key; a door error marked outage -> its read's key (``dispatcher`` /
    ``gateway`` — an engine read or a DOWN declaration is the dispatcher's own episode); the link stage's unreadable
    root (``ServeRootUnreadable``, a read through the gateway's /model/info the dispatcher never makes) -> the gateway
    key; the client's OWN connection pool timing out -> the client_pool timeout-configuration key. Everything else:
    the dispatcher sees it (None)."""
    try:
        if isinstance(exc, DispatcherUnavailable):
            return outage_key("dispatcher")
        if isinstance(exc, ServeRootUnreadable):
            return outage_key("gateway")
        if isinstance(exc, _DOOR_TYPES) and getattr(exc, "outage", False) is True:
            return outage_key(str(getattr(exc, "read", "") or ""))
        if (
            isinstance(exc, (*_DOOR_TYPES, *_HOST_CONFIG_TYPES))
            and (fault := _config_fault(exc)) is not None
        ):
            return config_key(fault)
        if isinstance(exc, httpx.PoolTimeout):
            return CLIENT_POOL_KEY
    except Exception:  # noqa: BLE001
        return None
    return None


#: The writer's actor (a choice: km status / GET /api/health render health.alert rows whatever the actor).
ALERT_ACTOR = "system:orchestrator"


def write_outage_alert(engine: Engine, key: str, facts: dict[str, Any] | None = None) -> bool:
    """Open ``key`` on the admin alert stream unless it is already open. Its OWN short transaction under
    ``pg_advisory_xact_lock(hashtext(key))`` (45 workers seeing the same outage write ONE row). True when a row was
    written. NEVER raises (a failed notification is logged; the hold / the re-queue proceeds)."""
    try:
        import json

        from sqlalchemy import text

        from km.health import store
        from km.health.types import WARN

        what = key.split(":", 1)[-1]
        if key == CLIENT_POOL_KEY:
            kind = "client_pool_timeout"
            detail = f"the client's own connection pool timed out ({what})"
        elif key.startswith(CONFIG_KEY_PREFIX):
            kind = what
            detail = _CONFIG_DETAIL.get(what, "configuration fault of ours ({what})").format(
                what=what
            )
        else:
            kind = "orchestrator_outage"
            detail = (
                f"the orchestrator could not reach the {what}; jobs hold and re-queue FREE "
                "(R-122-8/21). km-dispatch closes this key: the dispatcher key at its start-up, both "
                "keys on a mirror cycle that saw a 2xx forward (plan OUTAGE Row 3 (d))"
            )
        body = {
            "key": key,
            "kind": kind,
            # the alert stream's OWN severity vocabulary (km.health.types; km status / km health /
            # GET /api/health rank and mark by it — a lower-case "warn" renders "[?]")
            "severity": WARN,
            **(facts or {}),
            "detail": detail,
            "undo_hint": None,
        }
        from km.common.db import corpus_global_write_engine

        # PUS T1.5 (DESIGN §1.7 write side): an alert key is corpus-global; on the personal plane
        # it goes to km through this OWN short transaction (on the corpus plane: `engine` as given).
        with corpus_global_write_engine(engine).begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})
            if key in store.open_alerts(conn):
                return False
            conn.execute(
                text(
                    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:actor, :action, CAST(:ref AS jsonb))"
                ),
                {
                    "actor": ALERT_ACTOR,
                    "action": store.ALERT_ACTION,
                    "ref": json.dumps(body, default=str),
                },
            )
        log.warning("outage alert opened: %s %s", key, facts or {})
        return True
    except Exception as exc:  # noqa: BLE001 — never fatal to the hold or the re-queue
        log.warning("outage alert %s not written (swallowed): %s", key, exc_shape(exc))
        return False


#: The ``health.clear`` row's ``why`` per configuration fault (default: the R-131-1 original).
_CLEAR_WHY: dict[str, str] = {
    VISUAL_SMALL_IMAGE_FAULT: "an embed job's image call succeeded (OI-615 r1)",
    MIXED_INDEX_FAULT: "an embed job found the index and [search_header] equal (OI-1156)",
    ISOLATION_FAULT: "a conversion was started inside the empty network namespace (R-142-75)",
}


def clear_config_alert(
    engine: Engine, key: str, facts: dict[str, Any] | None = None
) -> bool | None:
    """R-131-1's closer: write ONE ``health.clear`` for a configuration key that is OPEN — the same short transaction
    under the same ``pg_advisory_xact_lock(hashtext(key))`` as :func:`write_outage_alert`, so an open and a clear of one
    key never interleave. True = a clear row was written; False = the key was not open (or is no configuration key);
    None = the read / write failed (logged, swallowed — NEVER raises, never fails the job that read the configuration
    sound)."""
    if not key.startswith(CONFIG_KEY_PREFIX):
        return False
    try:
        import json

        from sqlalchemy import text

        from km.common.db import corpus_global_write_engine
        from km.health import store

        # PUS T1.5 (DESIGN §1.7 write side): an alert key is corpus-global; on the personal plane
        # it goes to km through this OWN short transaction (on the corpus plane: `engine` as given).
        with corpus_global_write_engine(engine).begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})
            if key not in store.open_alerts(conn):
                return False
            conn.execute(
                text(
                    "INSERT INTO km.audit_log (actor, action, ref) VALUES (:actor, :action, CAST(:ref AS jsonb))"
                ),
                {
                    "actor": ALERT_ACTOR,
                    "action": store.CLEAR_ACTION,
                    "ref": json.dumps(
                        {
                            "key": key,
                            "why": _CLEAR_WHY.get(
                                key.removeprefix(CONFIG_KEY_PREFIX),
                                "an OCR door pass read the configuration sound (R-131-1)",
                            ),
                            **(facts or {}),
                        },
                        default=str,
                    ),
                },
            )
        log.warning("configuration alert cleared: %s %s", key, facts or {})
        return True
    except Exception as exc:  # noqa: BLE001 — never fatal to the job
        log.warning("configuration alert %s not cleared (swallowed): %s", key, exc_shape(exc))
        return None
