"""Durable embedding-health event log (OI-116).

`record_event` persists one row to `km.embed_probe` on its OWN short-lived
connection, committed immediately and deliberately OUTSIDE any caller
transaction. That matters because the primary writer is
``LLMClient.embed_texts``: an ``EmbedIntegrityError`` aborts the pipeline stage,
which rolls the stage transaction back (the orchestrator's one-transaction-per-stage
guarantee). A telemetry row written inside that transaction would be rolled back with
it — erasing the record of the very failure we need to keep. So this module opens its
own ``engine.begin()`` (auto-commit) and swallows every exception: a DB-less caller (an
eval script, a unit test with no reachable DB) must still work, and telemetry must
NEVER break a pipeline stage.

Note: the "own connection outside the stage txn" shape here is deliberate; it is not
the same as ``relate.py``'s prepare-phase READ connection (that opens a read outside the
stage txn for a different reason). The durable-write-survives-rollback property depends on
``engine.begin()`` committing immediately, which it does under SQLAlchemy 2.x.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.engine import Connection

logger = logging.getLogger(__name__)

#: Closed vocabulary for km.embed_probe.kind. `dup_scan` (OI-125) is the CROSS-REQUEST
#: md5(embedding) duplicate scan — a periodic, model-free summary event, unlike the four
#: per-request/per-trial kinds above it. See km.common.embed_dupscan.
EVENT_KINDS = ("inline_failed", "inline_recovered", "canary", "selftest", "dup_scan")

_INSERT_SQL = text(
    "INSERT INTO km.embed_probe (model, kind, passed, n_inputs, checks, detail) "
    "VALUES (:model, :kind, :passed, :n_inputs, CAST(:checks AS jsonb), CAST(:detail AS jsonb))"
)


#: OI-527 (a), S117-Q055: the production database's NAME (the same name tests/conftest.py's
#: ``_PRODUCTION_DB`` refuses). An UNDECLARED process never writes telemetry into it.
PRODUCTION_DB = "km"

#: The entrypoint that declared this process a production telemetry writer, or None. Set ONLY by
#: :func:`declare_production_writer` — the ``km`` CLI group (every worker and timer is a ``km``
#: subcommand) and km-api's lifespan startup. A measurement driver (eval/tools, scripts, km-eval)
#: never declares, so a failed batch it embeds with /etc/km/env's DSN can no longer commit an
#: ``inline_failed`` row into production ``km`` (the OI-527 incident: probe_id 2864).
_production_writer: str | None = None


def declare_production_writer(entrypoint: str) -> None:
    """Declare this PROCESS a production telemetry writer (OI-527 (a)).

    Called by the ``km`` CLI group callback ("km-cli") and km-api's lifespan ("km-api"). A driver
    that genuinely means to record telemetry into production ``km`` must call it explicitly, by
    name — there is no environment variable or config key that does it implicitly.
    """
    global _production_writer
    if not entrypoint:
        raise ValueError("declare_production_writer needs a non-empty entrypoint name")
    _production_writer = entrypoint


def production_writer() -> str | None:
    """The declared production-writer entrypoint of this process, or None (undeclared)."""
    return _production_writer


def record_event(
    *,
    model: str,
    kind: str,
    passed: bool,
    n_inputs: int,
    checks: list[dict],
    detail: dict | None = None,
) -> None:
    """Persist one embedding-health event; never raise, never retry.

    Opens its own engine.begin() so the row commits regardless of any caller
    transaction's fate. All exceptions (including engine-creation / connection
    failures) are swallowed with a WARNING — this is telemetry, not a pipeline step.

    OI-527 (a): when the resolved database (an empty one resolves to the DSN's user, as libpq
    does) is :data:`PRODUCTION_DB` and this process never
    called :func:`declare_production_writer`, the row is REFUSED — logged at WARNING with the
    event's model/kind/passed/n_inputs (so a driver's run log still shows the failure) and
    dropped WITHOUT connecting. Any other database writes exactly as before.
    """
    try:
        from km.common.db import corpus_global_write_engine

        # PUS T1.5: km.embed_probe is plane telemetry, written to km from either plane (DESIGN §1.7
        # write side; global-empty in km_personal). On the corpus plane this IS get_engine().
        engine = corpus_global_write_engine()
        # An EMPTY database in the DSN (".../5432" or ".../5432/") makes libpq default the
        # dbname to the USER — `km`, i.e. production (Fable r1 MINOR-1): resolve it the same way.
        target_db = engine.url.database or engine.url.username or ""
        if target_db == PRODUCTION_DB and _production_writer is None:
            logger.warning(
                "embed_health.record_event REFUSED (OI-527): undeclared process targets the "
                "production database %r — event model=%s kind=%s passed=%s n_inputs=%s dropped; "
                "point KM_DATABASE_URL at a clone or lane DB to keep it",
                PRODUCTION_DB,
                model,
                kind,
                passed,
                n_inputs,
            )
            return
        with engine.begin() as conn:
            conn.execute(
                _INSERT_SQL,
                {
                    "model": model,
                    "kind": kind,
                    "passed": passed,
                    "n_inputs": int(n_inputs),
                    "checks": json.dumps(checks or []),
                    "detail": json.dumps(detail or {}),
                },
            )
    except Exception as exc:  # noqa: BLE001 — telemetry must never break a caller
        logger.warning("embed_health.record_event failed (swallowed): %s", exc)


def unserved_phase_models(config: Any | None = None) -> tuple[str, ...]:
    """The phase-resolved embed aliases the CURRENT ``[system].phase`` does NOT serve (OI-368).

    Resolved through the same ``config.embed_text_model`` / ``embed_visual_model`` the
    ``km embed-probe`` CANARY writer uses. ``config`` may be a
    :class:`~km.common.config.Config`, a plain toml dict, or None (load it).

    ⚠ This agrees with the CANARY writer only, and that is exactly why the demotion is
    restricted to ``kind = 'canary'`` (see ``_RECENT_SQL``). A long-lived writer — a worker or
    ``km-api`` that was not restarted after the phase flip, or a process whose shell exported a
    different ``KM_SYSTEM_PHASE`` — keeps embedding through the OLD alias, and its
    ``inline_failed`` rows are real failed jobs on a live path. Those must never be demoted.

    The returned set is CLOSED — only the four ``km-embed-{text,visual}-{ingestion,retrieval}``
    aliases are candidates. That is the fail-safe direction: any other ``model`` value in the
    ledger (a bare test name, a future endpoint, a typo) keeps being SCORED. A caller must
    never file an unrecognised failing probe under "out of phase".
    """
    from km.common.config import (
        SYSTEM_PHASES,
        embed_text_model,
        embed_visual_model,
        load_config,
    )

    cfg = load_config() if config is None else config
    served = {embed_text_model(cfg), embed_visual_model(cfg)}
    every = {
        f"km-embed-{family}-{phase}" for family in ("text", "visual") for phase in SYSTEM_PHASES
    }
    return tuple(sorted(every - served))


def phase_scope(config: Any | None = None) -> tuple[str, tuple[str, ...]]:
    """``(resolved phase, unserved aliases)`` — what a reader needs to DISCLOSE the scope.

    The rendered line names both (OI-368 "Owed": name the swap transition), so an
    env-vs-toml disagreement about the phase is visible on the surface whose job is
    disclosure, rather than silently changing what gets scored.
    """
    from km.common.config import load_config, system_phase

    cfg = load_config() if config is None else config
    return system_phase(cfg), unserved_phase_models(cfg)


#: OI-368 — the window is split by SERVED-ness, not filtered by it. The scored numbers cover
#: the aliases the resolved phase serves; ``n_*_unserved`` carries the rest so a phase swap
#: cannot HIDE a row either (silent-degradation discoverability).
#:
#: ⚠ ONLY ``kind = 'canary'`` IS DEMOTABLE, and that restriction is load-bearing. The phase-swap
#: noise this scope exists to remove is canary rows: the ``km embed-probe`` timer runs a FRESH
#: process that resolves the current phase, so its last pre-switch firings (and any gap-time
#: transport failure, OI-180) land on the alias the phase no longer serves. An ``inline_failed``
#: / ``inline_recovered`` row is a different animal — ``llm.py`` writes it when a WORKER's real
#: embed batch failed integrity and the stage raised, and its model name comes from the config
#: that process LOADED. So an out-of-phase inline row means a process is still driving the old
#: alias (a worker not restarted after the flip — "workers execute the code they LOADED" — or a
#: stray ``KM_SYSTEM_PHASE`` in someone's shell). That is a live failure on a live path and
#: precisely what this line exists to catch; demoting it would be the silent degradation.
#:
#: A gap-time outage in an UNCHANGED phase no longer reads red (R-142-104, below): OI-180 still
#: WRITES transport failures as ``passed=false`` by design; the readers split them out.
#:
#: R-142-104 (4) — a SECOND split, by AVAILABILITY: a canary row on a served alias whose HARD failure
#: found no served endpoint (:func:`canary_row_unavailable`; the SQL twin is
#: :data:`_UNAVAILABLE_EXPR`) leaves the scored numbers too and is carried as
#: ``n_total_unavailable`` / ``last_unavailable_ts``. An out-of-phase row stays in the OI-368 split
#: (``unserved`` takes precedence), so no row is counted twice.
_RECENT_SQL = """
    SELECT kind,
           count(*) FILTER (WHERE NOT unserved AND NOT unavailable) AS n_total,
           count(*) FILTER (WHERE NOT passed AND NOT unserved AND NOT unavailable) AS n_failed,
           max(ts) FILTER (WHERE NOT unserved AND NOT unavailable) AS last_ts,
           max(ts) FILTER (WHERE NOT passed AND NOT unserved AND NOT unavailable)
             AS last_failed_ts,
           count(*) FILTER (WHERE unserved) AS n_total_unserved,
           count(*) FILTER (WHERE NOT passed AND unserved) AS n_failed_unserved,
           count(*) FILTER (WHERE unavailable AND NOT unserved) AS n_total_unavailable,
           max(ts) FILTER (WHERE unavailable AND NOT unserved) AS last_unavailable_ts
      FROM (
        SELECT kind, ts, passed, {unserved_expr} AS unserved,
               {unavailable_expr} AS unavailable
          FROM km.embed_probe
         WHERE ts > now() - make_interval(hours => :h){kind_clause}
      ) e
     GROUP BY kind
"""

# ---------------------------------------------------------------------------------------------
# R-142-104 (4) — AN UNSERVED ENDPOINT IS NOT A FAULT.
# ---------------------------------------------------------------------------------------------

#: Owner ruling R-142-104 (4), STANDING: endpoint availability is checked only where the endpoints
#: are needed or in use — never as a background health check; an unserved endpoint is the owner's
#: normal dev state, never a FAIL. The standing canary still records a HARD transport failure for
#: every alias it cannot reach (OI-180), so the READERS make the split, on the recorded row.
#:
#: The ledger carries ``checks[0].error_type`` and the message, NOT the dispatcher's engine-state
#: headers (``km.orchestrator.outage`` judges a live exception with them), so the rule is by type
#: and by the HTTP code in the httpx message. Error types that mean "no served endpoint answered":
#: the dispatcher's admission refusals and an unreachable dispatcher (its client module), and
#: httpx's connection / timeout family (a timeout is a dead engine or a wrong value, never an
#: answer — CLAUDE.md mistake 13). Deny by default: a type not named here stays SCORED.
UNAVAILABLE_ERROR_TYPES: tuple[str, ...] = (
    "DispatchGroupDown",
    "DispatcherUnavailable",
    "EngineNotServed",
    "ConnectError",
    "ConnectTimeout",
    "ReadTimeout",
    "WriteTimeout",
    "PoolTimeout",
    "TimeoutException",
    "NetworkError",
    "ReadError",
    "WriteError",
    "RemoteProtocolError",
)

#: ``HTTPStatusError`` codes that mean the alias found no served engine: 404 (the gateway has no
#: route for it — the 2026-11-12/14 rows), 409 (the dispatcher's not-served-in-phase), 408 / 504
#: (timeouts), 429 (the gateway's cooldown of a failing engine), 500 / 502 / 503 (the gateway could
#: not reach an upstream). Measured on ``km`` before the rule was set (30 days, read-only):
#: 520 ``500`` rows in 20 contiguous blocks (longest 244), adjacent to a passing row only at block
#: edges — the unserved signature, not a served engine erroring between good answers.
#: Every other code — 400 / 401 / 403 / 413 / 422 (our request or key is wrong) — stays SCORED.
UNAVAILABLE_HTTP_CODES: tuple[str, ...] = ("404", "408", "409", "429", "500", "502", "503", "504")

#: The httpx message shape the code is read from: ``"Client error '404 Not Found' for url …"`` /
#: ``"Server error '500 Internal Server Error' for url …"``.
_HTTP_CODE_RE = r"^(?:Client|Server) error '([0-9]{3}) "

#: The SQL twin of :func:`canary_row_unavailable` (bind params ``:unavail_types`` /
#: ``:unavail_codes``, expanding, and ``:unavail_re`` = :data:`_HTTP_CODE_RE`, bound because its
#: ``(?:`` would otherwise parse as a bind name). Pinned equal to the Python predicate on planted rows by
#: tests/unit/health/test_embed_canary_unserved.py.
#: Wrapped in COALESCE(…, false): a NULL anywhere (no ``checks``, an empty array, a missing key)
#: would otherwise make the row NULL-unavailable and drop it from EVERY count — scored included.
_UNAVAILABLE_EXPR = (
    "COALESCE((kind = 'canary' AND NOT passed"
    " AND jsonb_typeof(detail->'hard_failure') = 'boolean'"
    " AND (detail->>'hard_failure') = 'true'"
    " AND jsonb_typeof(checks) = 'array'"
    " AND ((checks->0->>'error_type') IN :unavail_types"
    "   OR ((checks->0->>'error_type') = 'HTTPStatusError'"
    "       AND substring(checks->0->>'error' from :unavail_re) IN :unavail_codes))), false)"
)


def canary_row_unavailable(kind: Any, passed: Any, checks: Any, detail: Any) -> bool:
    """True when a ledger row is a canary that found NO SERVED ENDPOINT (R-142-104 (4)). PURE.

    Only a FAILED ``canary`` row with ``detail.hard_failure`` (the probe got no answer at all —
    ``km embed-probe``'s transport arm) whose recorded error is in :data:`UNAVAILABLE_ERROR_TYPES`,
    or an ``HTTPStatusError`` with a code in :data:`UNAVAILABLE_HTTP_CODES`. A SOFT failure (the
    endpoint answered, wrongly: drift, identity) is never unavailable; nor is an ``inline_*`` row
    (a real embed on a live path), nor anything malformed (fail-safe: it stays scored).
    """
    try:
        if kind != "canary" or passed:
            return False
        if not isinstance(detail, dict) or detail.get("hard_failure") is not True:
            return False
        if not isinstance(checks, list) or not checks or not isinstance(checks[0], dict):
            return False
        error_type = checks[0].get("error_type")
        if not isinstance(error_type, str):
            return False
        if error_type in UNAVAILABLE_ERROR_TYPES:
            return True
        if error_type != "HTTPStatusError":
            return False
        error = checks[0].get("error")
        if not isinstance(error, str):
            return False
        m = re.match(_HTTP_CODE_RE, error)
        return bool(m) and m.group(1) in UNAVAILABLE_HTTP_CODES
    except Exception:  # noqa: BLE001 — a classifier error keeps the row scored
        return False


_ZERO_SUMMARY: dict[str, Any] = {
    "n_total": 0,
    "n_failed": 0,
    "last_ts": None,
    "last_failed_ts": None,
    "n_total_unserved": 0,
    "n_failed_unserved": 0,
    "n_total_unavailable": 0,
    "last_unavailable_ts": None,
    "by_kind": {},
}


def recent_events(
    conn: Connection,
    hours: int,
    kinds: Sequence[str] | None = None,
    *,
    unserved_models: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Summarise the last ``hours`` of km.embed_probe for the `km status` lines.

    Returns ``{n_total, n_failed, last_ts, last_failed_ts, by_kind}``. The four top-level
    numbers cover ONLY the requested ``kinds`` (every kind when ``kinds`` is None, which is
    the legacy shape); ``by_kind`` maps each kind PRESENT in the window to the same four
    fields, so one query serves a caller that scores some kinds and merely reports others.
    Read-only.

    THE KIND FILTER IS NOT COSMETIC (OI-185). ``km.embed_probe`` is a SHARED ledger — the
    standing canary probe, the inline in-request detector, the fail-closed ``--selftest``
    (which records ``passed=false`` BY DESIGN) and the periodic corpus-wide ``dup_scan``
    summary all write here (see ``EVENT_KINDS``). Any caller that scores ``NOT passed``
    without naming its kinds reports one subsystem's verdict under another subsystem's
    label; that is exactly how a one-shot dup_scan FAIL surfaced as "embed canary FAILED"
    and then self-cleared when it aged out of the rolling window.

    An EMPTY ``kinds`` sequence means "no kinds", not "all kinds" — it returns the zero
    summary without touching the DB, so a caller cannot accidentally widen its own filter.

    ``unserved_models`` (OI-368) names the aliases the CURRENT ``[system].phase`` does not
    serve — see :func:`unserved_phase_models`. ``kind = 'canary'`` rows on those aliases are
    SPLIT OUT, never dropped: they leave the scored numbers and appear as ``n_total_unserved``
    / ``n_failed_unserved`` (top level and per kind), so a phase swap can neither paint a 24 h
    FAIL with nothing wrong nor hide a row. **No other kind is ever demoted** — an out-of-phase
    ``inline_failed`` row is a real failed embed from a process still driving the old alias.
    ``None`` (the legacy shape) scores everything.

    R-142-104 (4): a ``canary`` row on a served alias that found NO SERVED ENDPOINT
    (:func:`canary_row_unavailable`) leaves the scored numbers too and is carried as
    ``n_total_unavailable`` / ``last_unavailable_ts`` (top level and per kind) — disclosed, never
    dropped, never scored. A wrong answer from a served endpoint (a SOFT row) stays scored.
    """
    params: dict[str, Any] = {"h": int(hours)}
    kind_clause = ""
    binds = []
    if kinds is not None:
        wanted = [str(k) for k in kinds]
        if not wanted:
            return dict(_ZERO_SUMMARY)
        kind_clause = " AND kind IN :kinds"
        binds.append(bindparam("kinds", expanding=True))
        params["kinds"] = wanted

    unserved = [str(m) for m in (unserved_models or [])]
    if unserved:
        # `kind = 'canary'` is the whole point — see the _RECENT_SQL comment.
        unserved_expr = "(kind = 'canary' AND model IN :unserved)"
        binds.append(bindparam("unserved", expanding=True))
        params["unserved"] = unserved
    else:
        unserved_expr = "false"

    binds.append(bindparam("unavail_types", expanding=True))
    binds.append(bindparam("unavail_codes", expanding=True))
    params["unavail_types"] = list(UNAVAILABLE_ERROR_TYPES)
    params["unavail_codes"] = list(UNAVAILABLE_HTTP_CODES)
    params["unavail_re"] = _HTTP_CODE_RE

    stmt = text(
        _RECENT_SQL.format(
            kind_clause=kind_clause,
            unserved_expr=unserved_expr,
            unavailable_expr=_UNAVAILABLE_EXPR,
        )
    ).bindparams(*binds)

    by_kind: dict[str, dict[str, Any]] = {}
    for row in conn.execute(stmt, params).mappings():
        by_kind[str(row["kind"])] = {
            "n_total": int(row["n_total"]),
            "n_failed": int(row["n_failed"]),
            "last_ts": row["last_ts"],
            "last_failed_ts": row["last_failed_ts"],
            "n_total_unserved": int(row["n_total_unserved"]),
            "n_failed_unserved": int(row["n_failed_unserved"]),
            "n_total_unavailable": int(row["n_total_unavailable"]),
            "last_unavailable_ts": row["last_unavailable_ts"],
        }
    return {
        "n_total": sum(v["n_total"] for v in by_kind.values()),
        "n_failed": sum(v["n_failed"] for v in by_kind.values()),
        "last_ts": max((v["last_ts"] for v in by_kind.values() if v["last_ts"]), default=None),
        "last_failed_ts": max(
            (v["last_failed_ts"] for v in by_kind.values() if v["last_failed_ts"]), default=None
        ),
        "n_total_unserved": sum(v["n_total_unserved"] for v in by_kind.values()),
        "n_failed_unserved": sum(v["n_failed_unserved"] for v in by_kind.values()),
        "n_total_unavailable": sum(v["n_total_unavailable"] for v in by_kind.values()),
        "last_unavailable_ts": max(
            (v["last_unavailable_ts"] for v in by_kind.values() if v["last_unavailable_ts"]),
            default=None,
        ),
        "by_kind": by_kind,
    }


def served_phase_models(config: Any | None = None) -> tuple[str, ...]:
    """The embed aliases the CURRENT ``[system].phase`` serves (the complement of
    :func:`unserved_phase_models`), resolved through the canary writer's own resolvers."""
    from km.common.config import embed_text_model, embed_visual_model, load_config

    cfg = load_config() if config is None else config
    return tuple(sorted({embed_text_model(cfg), embed_visual_model(cfg)}))


#: OI-519 — the NEWEST canary row per served alias in the window, for the serve-identity note.
#: Bounded by the ts index (``embed_probe_ts_idx``) to the window; DISTINCT ON sorts only the
#: window's canary rows for the named aliases (≈ 100/alias/day at the 15-minute cadence).
_LATEST_CANARY_SQL = """
    SELECT DISTINCT ON (model) model, passed, ts, checks, detail
      FROM km.embed_probe
     WHERE ts > now() - make_interval(hours => :h)
       AND kind = 'canary'
       AND model IN :models
     ORDER BY model, ts DESC
"""


def latest_canary_rows(
    conn: Connection, hours: int, models: Sequence[str]
) -> dict[str, dict[str, Any]]:
    """``{model: {"passed", "ts", "detail", "unavailable"}}`` — the newest ``canary`` row per
    alias in the window (OI-519). One reader, two renderers: ``km status``'s canary + pin lines and
    ``km health``'s ``embed.canary`` read it through :func:`serve_identity_notes`. Read-only."""
    wanted = [str(m) for m in models]
    if not wanted:
        return {}
    stmt = text(_LATEST_CANARY_SQL).bindparams(bindparam("models", expanding=True))
    out: dict[str, dict[str, Any]] = {}
    for row in conn.execute(stmt, {"h": int(hours), "models": wanted}).mappings():
        detail = row["detail"]
        if isinstance(detail, str):
            try:
                detail = json.loads(detail)
            except ValueError:
                detail = {}
        checks = row["checks"]
        if isinstance(checks, str):
            try:
                checks = json.loads(checks)
            except ValueError:
                checks = None
        detail = detail if isinstance(detail, dict) else {}
        out[str(row["model"])] = {
            "passed": bool(row["passed"]),
            "ts": row["ts"],
            "detail": detail,
            # R-142-104 (4): this newest row found no answering endpoint (REVIEW M6).
            "unavailable": canary_row_unavailable("canary", row["passed"], checks, detail),
        }
    return out


def serve_identity_notes(latest: dict[str, dict[str, Any]]) -> list[str]:
    """The operator notes for the newest canary rows (PURE; OI-519 row 2 + Fable r2 fold 4).

    A FAILED newest row carrying a C2b classification renders its verdict ("serve config
    changed since pin (<fields>) — …", "no READABLE identity field moved — …", "identity
    unknown (legacy pin)"); a PASSED newest row carrying ``serve_identity_stale`` renders the
    ``--stamp-identity`` hint. Nothing else renders. Never changes a status by itself.
    """
    from km.common.embed_pin import reference_miss_message, stale_message

    notes: list[str] = []
    for model in sorted(latest):
        row = latest[model]
        detail = row.get("detail") or {}
        if not row.get("passed"):
            msg = reference_miss_message(model, detail)
            if msg:
                notes.append(msg)
        elif (
            isinstance(detail.get("serve_identity_stale"), dict) and detail["serve_identity_stale"]
        ):
            notes.append(stale_message(model, detail["serve_identity_stale"]))
    return notes


# ---------------------------------------------------------------------------------------------
# R-131-10 (OI-481 (d)) — THE RECOVERED STATE.
# ---------------------------------------------------------------------------------------------

#: K — how many CONSECUTIVE whole passing probe RUNS each served alias must show after the
#: window's last scored failure before ``embed.canary`` stops reading FAIL and reads WARN
#: "recovered at <t>; N failed probe(s) in the last 24 h" (owner ruling R-131-10, option 1).
#: K IS LANE-CHOSEN: the ruling names "K" and leaves it unset.
#:
#: The unit is the RUN, never the row (Fable r1 MAJOR-1). The deployed writer
#: (``deploy/systemd/km-embed-probe.service``: ``KM_EMBED_PROBE_TRIALS=3``, every 15 min) writes
#: one ``canary`` row PER TRIAL, ``detail.trial`` = 0, 1, 2 …; a HARD failure writes its row and
#: stops that family's run, a SOFT failure writes its row and the run continues. Counting rows let
#: an engine that failed trial 0 of EVERY run read "recovered" off that same run's trials 1–2. A run
#: is identified by its ``trial = 0`` row: a run whose trial 0 lies after the last scored failure
#: contains no failure (every scored row after ``since`` passed by construction), so the number of
#: passing ``trial = 0`` rows after ``since`` IS the number of consecutive clean runs. Trial-count
#: agnostic (a manual ``--trials 25`` sweep is still one run). Limit: the newest counted run may
#: still be in flight; a later failing trial in it moves ``since`` and the reading returns to FAIL.
#:
#: 2 is the smallest K under which an engine that fails one run and passes the next, alternately,
#: never reads recovered (K = 1 would read WARN after every clean run). At the 15-minute cadence
#: it costs about 30 minutes (two clean runs) of FAIL after a genuine recovery. A code constant,
#: not a km.toml key, so `km status` and `km health` cannot disagree about it.
CANARY_RECOVERY_RUNS = 2

#: Clean RUNS per alias strictly after the window's last scored failure: passing ``canary`` rows
#: that are a run's first trial (``detail->>'trial' = '0'``). Bounded by ``embed_probe_ts_idx``
#: to (since, now]. A row without a ``trial`` key never counts (fail-safe: the reading stays FAIL
#: until the window ages out). The ``passed`` filter is belt and braces.
_RECOVERY_SQL = """
    SELECT model, count(*) AS n_runs, min(ts) AS first_run_ts
      FROM km.embed_probe
     WHERE ts > :since
       AND ts > now() - make_interval(hours => :h)
       AND kind = 'canary'
       AND passed
       AND detail->>'trial' = '0'
       AND model IN :models
     GROUP BY model
"""


def scored_failure_summary(ev: dict[str, Any], scoring_kinds: Sequence[str]) -> dict[str, Any]:
    """``{n_total, n_failed, last_ts, last_failed_ts, scored}`` over ``scoring_kinds`` only (PURE).

    ``recent_events``' top-level numbers cover EVERY requested kind — ``selftest`` included,
    which records ``passed=false`` BY DESIGN (OI-185). A reader that scores must sum the
    scoring kinds itself; this is that sum, shared by ``km status`` and ``km health``.
    ``scored`` is the per-kind dict restricted to the scoring kinds (for the breakdown)."""
    by_kind = ev.get("by_kind") or {}
    scored = {k: v for k, v in by_kind.items() if k in scoring_kinds}
    return {
        "n_total": sum(int(v.get("n_total") or 0) for v in scored.values()),
        "n_failed": sum(int(v.get("n_failed") or 0) for v in scored.values()),
        "last_ts": max((v["last_ts"] for v in scored.values() if v.get("last_ts")), default=None),
        "last_failed_ts": max(
            (v["last_failed_ts"] for v in scored.values() if v.get("last_failed_ts")),
            default=None,
        ),
        "scored": scored,
    }


def recovery_verdict(
    runs: dict[str, dict[str, Any]],
    models: Sequence[str],
    k: int = CANARY_RECOVERY_RUNS,
    unserved_after: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Decide "recovered" from per-alias clean runs after the last failure (PURE).

    ``runs`` maps alias -> ``{"n_runs", "first_run_ts"}``. RECOVERED iff ``models`` is
    non-empty and EVERY served alias shows at least ``k`` clean probe runs after the last scored
    failure. Fail-safe: no served aliases (scope unavailable) or a served alias with no run after
    the failure is NOT recovered — the reading stays FAIL. ``recovered_at`` is when the LAST alias
    to recover started its first clean run (the moment the whole served set was passing).

    ``unserved_after`` (s142-small2 review MINOR-1, R-142-104 (4)) maps an alias to the ts of its
    newest row when that row found no answering endpoint and only an owner takedown can explain
    its failures (see :func:`canary_recovery`); such an alias counts as recovered without ``k``
    runs, at that ts. ``unserved_after`` in the verdict lists the aliases recovered that way."""
    if k < 1:
        raise ValueError(f"recovery K must be >= 1, got {k}")
    wanted = [str(m) for m in models]
    gone = unserved_after or {}
    counts = {m: int((runs.get(m) or {}).get("n_runs") or 0) for m in wanted}
    by_gone = sorted(m for m in wanted if counts[m] < k and m in gone)
    recovered = bool(wanted) and all(counts[m] >= k or m in gone for m in wanted)
    recovered_at = (
        max(
            (runs[m]["first_run_ts"] if counts[m] >= k else gone[m] for m in wanted),
            default=None,
        )
        if recovered
        else None
    )
    return {
        "recovered": recovered,
        "recovered_at": recovered_at,
        "k": k,
        "unit": "run",
        "runs_after": counts,
        "unserved_after": by_gone,
    }


def unserved_recovery_note(recovery: dict[str, Any] | None) -> str:
    """The clause both renderers append when :func:`recovery_verdict` recovered an alias by an
    unanswered newest row instead of K clean runs (PURE; "" otherwise)."""
    gone = (recovery or {}).get("unserved_after") or []
    if not gone:
        return ""
    return (
        f" — or, for {', '.join(gone)}, its newest probe found no answering endpoint after a "
        "takedown-only failure (R-142-104)"
    )


#: Failed canary rows per alias in the window (bounded by ``embed_probe_ts_idx``): what
#: :func:`canary_recovery` reads to decide whether an alias's failures are takedown-only.
_FAILED_CANARY_SQL = """
    SELECT model, checks, detail
      FROM km.embed_probe
     WHERE ts > now() - make_interval(hours => :h)
       AND kind = 'canary'
       AND NOT passed
       AND model IN :models
"""


def takedown_failure(checks: Any) -> bool:
    """True when a FAILED canary row's checks are ONLY ``transport_after_served`` errors of the
    availability vocabulary (PURE; s142-small2 review MINOR-1). That row is the race of an owner
    taking the engine down mid-run: the endpoint answered, then stopped answering with an
    unavailable-class error. Anything else (a wrong answer beside it, a 401, no checks) is False."""
    if not isinstance(checks, list) or not checks:
        return False
    for c in checks:
        if not isinstance(c, dict) or c.get("check") != "transport_after_served":
            return False
        as_hard = [{**c, "check": "transport"}]
        if not canary_row_unavailable("canary", False, as_hard, {"hard_failure": True}):
            return False
    return True


def canary_recovery(
    conn: Connection,
    hours: int,
    models: Sequence[str],
    since: Any,
    k: int = CANARY_RECOVERY_RUNS,
) -> dict[str, Any]:
    """R-131-10 — has every served alias completed ``k`` clean probe runs since ``since`` (the
    window's last scored failure)? Read-only; see :func:`recovery_verdict`. A ``since`` of None
    (no failure in the window) or no ``models`` returns not-recovered without touching the DB —
    the caller only asks when there IS a failure to recover from.

    R-142-104 (4) / s142-small2 review MINOR-1: an alias whose NEWEST row (after ``since``) found
    no answering endpoint, and whose every failed canary row in the window is either such an
    unanswered row or a :func:`takedown_failure`, is recovered by that row — an owner taking the
    engine down mid-run must not hold the reading at FAIL for the window. A wrong answer is never
    superseded (any other failed row keeps the K-run rule). ``km status`` and ``km health`` both
    read this function, so they stay in lockstep."""
    wanted = [str(m) for m in models]
    if since is None or not wanted:
        return recovery_verdict({}, wanted, k)
    stmt = text(_RECOVERY_SQL).bindparams(bindparam("models", expanding=True))
    runs: dict[str, dict[str, Any]] = {}
    for row in conn.execute(stmt, {"since": since, "h": int(hours), "models": wanted}).mappings():
        runs[str(row["model"])] = {
            "n_runs": int(row["n_runs"]),
            "first_run_ts": row["first_run_ts"],
        }
    unserved_after: dict[str, Any] = {}
    latest = latest_canary_rows(conn, hours, wanted)
    candidates = {
        m
        for m, r in latest.items()
        if r.get("unavailable") is True and r.get("ts") is not None and r["ts"] > since
    }
    if candidates:
        fstmt = text(_FAILED_CANARY_SQL).bindparams(bindparam("models", expanding=True))
        for row in conn.execute(fstmt, {"h": int(hours), "models": sorted(candidates)}).mappings():
            checks, detail = row["checks"], row["detail"]
            if isinstance(checks, str):
                checks = json.loads(checks)
            if isinstance(detail, str):
                detail = json.loads(detail)
            if not (
                canary_row_unavailable("canary", False, checks, detail) or takedown_failure(checks)
            ):
                candidates.discard(str(row["model"]))
        unserved_after = {m: latest[m]["ts"] for m in candidates}
    return recovery_verdict(runs, wanted, k, unserved_after)
