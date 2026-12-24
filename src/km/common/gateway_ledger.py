"""OI-179 — the persisted per-request gateway outcome ledger.

WHAT WAS UNANSWERABLE, AND WHY
==============================
The 500-doc run scorecard §7-C4 reads: *"Timeout / 499 census by host: NOT MEASURED — there is
no persisted per-request error ledger, and the only durable proxy is job-level retries, and
job-level retries are ZERO on every model-plane stage."* That last clause is the trap: with
``[orchestrator].max_attempts = 1`` the job-level proxy is **structurally incapable** of
registering a transient failure, so "zero retries" carries no information about gateway health
at all. Meanwhile :class:`km.common.llm.LLMClient` retries ×3 *inside* a single job attempt —
so every 429, every 5xx, every ReadTimeout that a retry papered over was, and still is,
invisible in persisted state. The 2026-07-24 499 burst on ``km-extract-1`` is remembered as an
anecdote for exactly this reason, and OI-134 (load arbitration) and OI-155 (per-host
concurrency) are both blocked on data that was never written down.

This module writes it down: **one record per ATTEMPT**, not per call. A call that timed out
twice and then succeeded produces three records; collapsing them into one "ok" would rebuild
the blind spot at a different level.

WHY A FILE LEDGER AND NOT A TABLE (the design choice)
=====================================================
The OI-29 discoverability design named this decision in advance — falsifier **F-3**: *"If
``llm.transport_retry`` at one row per retry floods ``km.degradations`` (a 500-doc campaign
issues millions of model calls), the per-request ledger needs its own aggregate-shaped table,
not this one. Mitigation: OI-179 is scoped separately for exactly this reason; do not let it be
the first client of the ledger."* Three properties of this system decide it the rest of the way:

1. **Volume.** The scored run booked 79,719 contradict jobs alone; per-request attempts across
   extract/ocr/embed/resolve/relate/contradict/regen_pages are in the millions per campaign. A
   row per attempt in Postgres is a table that grows faster than every content table, on a host
   whose 20 GiB ceiling is PERMANENT (R9) and which has no retention policy for the tables it
   already has (OI-50, OI-199).
2. **The connection budget.** Worst case is **116 of 120** connections (D-IMPL-69). Forty-five
   worker processes taking a pool checkout on a *per-model-request* path is precisely the class
   of change that budget forbids, and a buffered DB writer still needs an engine — which the
   eval tooling, ``km-eval``, and the CLI probes that import this module do not always have.
3. **The question is asked offline.** OI-179 exists to make *post-drain campaign forensics* and
   NFR measurement possible. Nothing renders this per request; a census is computed once, after
   the fact, by :func:`census` over :func:`read`. Append-only JSONL is the right shape for a
   write-many/read-once record, and it survives a Postgres outage — including the OOM class that
   took the cluster down for nine minutes on 2026-08-04 (OI-201), which is *exactly* the window
   whose gateway behaviour an operator would most want to reconstruct.

The cost of the choice is stated plainly: this ledger is **not** queryable from SQL, it is
per-host and per-process, and it is not backed up (backups are local-only by accepted risk,
D-IMPL-85/101). A later session that wants a `km status` line takes an *aggregate* — counts per
(model, outcome, hour) — into a table; it does not move the per-attempt rows there.

**Measured cost** (2026-08-07, this host, 20,000 records through the real write path):
**9.05 µs per attempt** including amortised file writes, and **460 bytes per record on disk**
(≈2.3 GB per 5 M attempts). The time is six orders of magnitude under the requests it observes
— seconds to tens of minutes — which is what makes always-on affordable. The *space* is not
free: a campaign-scale tree wants a retention horizon, which is why :func:`prune` exists and
why its timer is an owed patch rather than an optional nicety. Records keep every field even
when null, deliberately — a forensics file whose columns appear and vanish is materially worse
to work with in `jq`/DuckDB than one that is 2× smaller.

SAFETY PROPERTIES (this module is imported by every worker)
===========================================================
* **Never raises.** Every entry point swallows. Telemetry that can break a model call is worse
  than no telemetry, and ``llm.py`` sits in all 45 workers' import graph.
* **Bounded memory.** The buffer is hard-capped at :data:`MAX_BUFFER`; past it records are
  DROPPED and counted, and the count is stamped on the next record that is kept
  (``dropped_since_last``) so a reader can never mistake a truncated ledger for a clean one.
  This mirrors ``km.degradations.dropped_since_last`` (OI-29 design §3.5) deliberately: the same
  disclosure rule, so both surfaces phrase counts as lower bounds for the same reason.
* **Self-disabling.** After :data:`MAX_CONSECUTIVE_FAILURES` failed flushes the process stops
  trying, logs once at ERROR, and costs nothing further. A full disk must not turn into a
  per-request `OSError` storm.
* **Wire safety (T10-DA-1).** A record may carry an exception's TYPE NAME only, never its text:
  raw exception text can carry DSNs and internal state. :func:`error_name` is the sanctioned
  accessor, the same contract as ``km.common.degradations.record.exception_detail``.
* **No response bodies, ever.** Only status codes, sizes, and an allowlisted set of
  ``x-litellm-*`` response headers plus ``x-km-endpoint`` (dispatcher attribution) are recorded.
  AMENDED BY CITATION (XBATCH 6A-i, session 120, owner ruling R-120-4 on packet Q3): a record
  may also carry four SCALARS read from an ok non-stream chat body — ``finish_reason``,
  ``stop_reason``, ``prompt_tokens``, ``completion_tokens`` — never body TEXT; EXTENDED by one
  scalar (plan WATCH Row 4 commit 4, R-122-16): ``cut_screen``, an ENUM verdict of the length-cut
  screen computed from the body, never its text. Each is type-checked at
  :func:`record_attempt` (a str of at most :data:`MAX_REASON_LEN` characters, or a non-negative
  non-bool int) and booked null otherwise. Body capture stays OI-392's off-by-default lever.
  EXTENDED by citation (WA-5, OI-1173, owner R-147-9: per call the finish reason, tokens, duration and the repeated
  segment's period in characters and tokens with its repeat count, "counts only"): on a ``length`` / ``repetition``
  row, ``content_chars``, ``loop_period_chars``, ``loop_period_tokens``, ``loop_repeats``, ``loop_chars`` (ints) and
  ``capture_id`` (the NAME of a local-only body-copy file, matched to :data:`CAPTURE_ID_RE`, never text); on every
  extraction reply, ``reply_parse`` (an enum, controller D-1656). The text of those calls survives only in that copy,
  under a ``local-only/`` path outside this tree (``km.common.llm``).

ALWAYS-ON, WITH A KILL SWITCH
=============================
Default **enabled**; ``KM_GATEWAY_LEDGER=0`` turns it off. A telemetry surface that ships
default-off reproduces the exact failure OI-179 documents — the run was not instrumented because
instrumenting it was never switched on — so the default is the answerable one. It is affordable:
the per-attempt cost is a dict construction and a list append (microseconds) against requests
whose observed latency is seconds to tens of minutes; the file write is amortised over
:data:`FLUSH_EVERY` records. ``km.toml`` is not read here on purpose (this lane may not edit it,
and a worker-hot-path switch that lives in the `config` table would be un-overridable per
process once seeded — see CLAUDE.md's ``effective_config`` gotcha); env is the right home.

Retention is :func:`prune`, wired to nothing yet (same posture as
:mod:`km.common.trace_retention`); the timer/CLI carrier is requested in this lane's patch file.
"""

from __future__ import annotations

import atexit
import datetime as _dt
import json
import logging
import os
import re
import shutil
import signal
import socket
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from km.common.deadline import DEADLINE_KINDS, DEADLINE_SOURCES
from km.common.jsonl import jsonl_lines

logger = logging.getLogger(__name__)

__all__ = [
    "FLUSH_EVERY",
    "FLUSH_INTERVAL_S",
    "MAX_BUFFER",
    "MAX_CONSECUTIVE_FAILURES",
    "MAX_REASON_LEN",
    "NEAR_TIMEOUT_MS",
    "OUTCOMES",
    "UPSTREAM_HEADERS",
    "buffered",
    "breach_class",
    "census",
    "classify_exception",
    "classify_status",
    "disabled",
    "dropped_total",
    "enabled",
    "error_name",
    "flush",
    "giveups_total",
    "install_sigterm_flush",
    "ledger_dir",
    "prune",
    "GRAPH_PURPOSES",
    "PURPOSE_ADJUDICATE",
    "PURPOSE_ASK",
    "PURPOSE_CONFLICT_VERIFY",
    "PURPOSE_EVAL",
    "PURPOSE_GRAPH_ADMIT",
    "PURPOSE_GRAPH_LINK",
    "PURPOSE_PROPERTY_MAP",
    "purpose",
    "read",
    "record_attempt",
    "request_context",
    "request_unit",
    "reset",
    "sigterm_flush_and_die",
    "unit_class",
    "validate_purpose",
    "validated_purpose",
]

#: The closed outcome vocabulary. Deliberately small: the HTTP status carries the detail, so
#: ``status`` covers 408 / 499 / 429 / 5xx / 4xx alike and the census splits them by code. A
#: bigger vocabulary would put the same fact in two fields and let them disagree.
#:
#: * ``ok``       — 2xx.
#: * ``status``   — any non-2xx response actually received (``status`` field carries the code).
#: * ``timeout``  — an httpx timeout (connect/read/write/pool). The 408-as-524 class the
#:                  Cloudflare incident produced arrives as ``status`` 408/524, not here.
#: * ``transport``— any other transport failure (connect refused, protocol error, disconnect).
#: * ``refused``  — the request was never sent (config not ready, client-side guard).
#: * ``replayed`` — OI-1323 (b): NO request was sent; a journaled job's earlier claim answered this call and its raw
#:                  2xx body was replayed (no ticket, no engine time). The row carries the ORIGINAL's tokens: SAVED
#:                  work, which every reader counts APART — never as an attempt, a call or engine output
#:                  (:data:`ENGINE_OUTCOMES`).
OUTCOMES = ("ok", "status", "timeout", "transport", "refused", "replayed")
#: The outcomes of a request that was actually sent (or refused before sending) — everything but ``replayed``.
ENGINE_OUTCOMES = ("ok", "status", "timeout", "transport", "refused")

#: Response headers copied into ``upstream``. LiteLLM stamps the resolved deployment on these,
#: which is how an alias (``km-extract-1``) becomes an upstream identity in the record without
#: this module knowing anything about the external route table (docs/model-mapping.md is the
#: AgentKM-side reference and the live map lives in the owner's separate LiteLLM project).
#: ``x-km-endpoint`` is stamped by the OI-102 dispatcher (``km.dispatch.server``), not LiteLLM —
#: it is the per-request engine attribution the dispatcher forwards to (see
#: ``docs/CURRENT-STATE.md`` on the dispatcher/engine split).
UPSTREAM_HEADERS = (
    "x-litellm-model-id",
    "x-litellm-model-api-base",
    "x-litellm-call-id",
    "x-litellm-attempted-retries",
    "x-litellm-response-cost",
    "x-km-endpoint",
    # plan OUTAGE Row 3 (c): the engine's state after the dispatcher noted this forward (down | up), and on the
    # dispatcher's OWN 502 the httpx type it failed with — so every attempt row records what the classifier read.
    "x-km-engine-state",
    "x-km-forward-error",
    # OI-1323 (c2): km-dispatch's route-transient mark (open) — a final 5xx under it is re-queued free.
    "x-km-route-transient",
)

#: Records buffered before a flush is attempted.
FLUSH_EVERY = 32

#: Seconds after which a partially-filled buffer flushes anyway, so a low-rate process (a CLI
#: probe, the embed canary) does not sit on unwritten records indefinitely.
FLUSH_INTERVAL_S = 30.0

#: Hard cap on buffered records. Past it records are dropped and counted. 4,096 records at
#: ~400 bytes of Python object each is well under a megabyte — a bound chosen so a wedged
#: filesystem costs a worker memory it can spare, not memory it cannot.
MAX_BUFFER = 4096

#: Consecutive failed flushes before the process gives up permanently.
MAX_CONSECUTIVE_FAILURES = 3

#: XBATCH 6A (session 120, R-120-4): the census's near-timeout line for per-call SERVICE time —
#: 0.9 x the 3700 s gateway timeout (R-124-3; was 1800 s — the extract client read timeout is
#: 3800 s, above it). A literal in the [extraction].gateway_timeout_s mirror's form, kept in
#: lockstep by km.orchestrator.bounds.mirror_relations. REPORT-ONLY: the owner's timeout watch
#: reads it (F-18 statement: the only cap trigger is a breach, a non-OK outcome); nothing gates on it.
NEAR_TIMEOUT_MS = 0.9 * 3700 * 1000.0

#: How long the SIGTERM handler waits for :data:`_lock` before giving up (OI-322 / review MAJOR-4).
#: Short by design: the handler runs on the way OUT of the process, and a stop that waits is a stop
#: systemd eventually turns into a SIGKILL. Two seconds is far longer than any critical section in
#: this module (a dict build and a list append) and far shorter than a unit's TimeoutStopSec.
SIGTERM_LOCK_TIMEOUT_S = 2.0

#: Default root. Under ``/srv/km/derived`` because that is the declared home of derived,
#: regenerable artifacts (CLAUDE.md storage layout) — this ledger is diagnostics, not
#: provenance, and losing it must never be a provenance event.
DEFAULT_DIR = "/srv/km/derived/gateway-ledger"
#: The production root as shipped. :data:`DEFAULT_DIR` may be repointed (the test suites pin it to a temp root); the
#: refusal below checks both, so a KM_GATEWAY_LEDGER_DIR naming the literal production path is refused too (OI-1118).
PRODUCTION_DIR = DEFAULT_DIR

#: OI-1118: a process with this switch set (truthy) never writes into its :data:`DEFAULT_DIR`: a flush whose resolved
#: root is the default root DROPS its batch (counted in :func:`refused_total`, logged once) instead of writing it. The
#: test suite's conftest exports it, so every child process a test spawns inherits it, and test-only tools set it
#: themselves; production units never set it, so production behaviour is unchanged. A refusal is not a failed flush: it
#: never counts toward :data:`MAX_CONSECUTIVE_FAILURES` and is not disclosed as ``dropped_since_last``.
REFUSE_DEFAULT_ENV = "KM_GATEWAY_LEDGER_REFUSE_DEFAULT"

#: OI-1118 / D-890 (b): set (one way, never cleared by :func:`reset`) when this process builds a
#: ``km.common.llm.LLMClient`` on an INJECTED transport (an ``httpx.MockTransport`` in a test or a plain-python
#: probe; production never passes one). Such a process's records are not real gateway attempts, so the default /
#: production root is refused exactly as with :data:`REFUSE_DEFAULT_ENV`; a redirected root is still written.
_refuse_default_in_process = False

_purpose: ContextVar[str | None] = ContextVar("km_gateway_ledger_purpose", default=None)

#: OI-363 (the ``purpose()`` tagging half, W8-6): the tags the in-tree NON-WORKER callers stamp.
#: ``stage`` comes from ``KM_WORKER_INSTANCE`` and only the 45 systemd workers set it, so these
#: callers otherwise land in one undifferentiated ``unknown`` bucket. The vocabulary is OPEN (a
#: one-off probe may name itself — see :func:`validate_purpose`); these are the named ones.
PURPOSE_ADJUDICATE = "adjudicate"  # entity-merge campaign, standing stage, canary
PURPOSE_ASK = "ask"  # the retrieval `/ask` path in km-api
PURPOSE_EVAL = "eval"  # km-eval live adapters, gold tooling, eval/tools drivers
#: Session 147 K3 CF-1 (lane L1a; DESIGN-KG r1.5 A-6 / 1.12 COST TAGS): the four ledger purposes of the new graph's
#: model calls. Each new stage constructs its client with its own purpose (``LLMClient(purpose=...)``) and sets a unit
#: per call (:func:`request_unit`: the cell and generator for a link decision, the method for a mapping, the class for
#: a verifier call), so KG-REQ R2-D1 (a)'s cost per stage is met by construction. No call is made with them at CF-1.
PURPOSE_GRAPH_ADMIT = "graph_admit"  # the admission residue call (lane L2; code-only by default)
PURPOSE_GRAPH_LINK = "graph_link"  # the link stage's decision call (lane L3a)
PURPOSE_PROPERTY_MAP = "property_map"  # the property mapper (lane L4)
PURPOSE_CONFLICT_VERIFY = "conflict_verify"  # the conflict verifier (lane L5)
#: The four, in one tuple (pinned as valid slugs by tests/unit/graph/contract/test_vocab_rows.py).
GRAPH_PURPOSES: tuple[str, ...] = (
    PURPOSE_GRAPH_ADMIT,
    PURPOSE_GRAPH_LINK,
    PURPOSE_PROPERTY_MAP,
    PURPOSE_CONFLICT_VERIFY,
)

#: A tag is a lower-case slug. No ``/``: the latency check keys cells ``model/stage`` and splits
#: on the LAST ``/``; no ``:``, which is the census's own ``purpose:`` namespace separator.
_PURPOSE_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")

#: The census key prefix for a record with a purpose and NO worker stage. A purpose never shares a
#: key with a worker stage, so a driver tagged ``"extract"`` cannot join the worker ``extract``
#: population (I8's headline) — a structural guarantee, not a naming convention.
PURPOSE_KEY_PREFIX = "purpose:"

#: OI-363 / OI-392: the WORK UNIT a request is for — ``page`` / ``figure`` / ``chunk_batch`` /
#: ``claim_batch`` / ``pair``. A ContextVar for the same reason :data:`_purpose` is one: the
#: caller that knows the unit is several frames above the transport, and threading a parameter
#: through every call site is the edit this module was designed to avoid.
_unit: ContextVar[str | None] = ContextVar("km_gateway_ledger_unit", default=None)

#: OI-363 / OI-392: the DOCUMENT and JOB a request belongs to. Without these the ledger cannot be
#: joined to anything — it is per-process JSONL with no key into the corpus, which is exactly why
#: the per-document timeline needed its own carrier. ``km.common.llm`` sets this once per job from
#: ``DispatchContext``, which ``run_job`` already populates, so there is ONE writer.
_doc_job: ContextVar[tuple[str | None, int | None]] = ContextVar(
    "km_gateway_ledger_doc_job", default=(None, None)
)

_lock = threading.Lock()
_buffer: list[dict[str, Any]] = []
_dropped = 0
_failures = 0
_disabled = False
_enabled: bool | None = None
_dir: Path | None = None
_last_flush = time.monotonic()
_atexit_registered = False
_sigterm_installed = False
_giveups = 0
_refused = 0
_refusal_logged = False


# --------------------------------------------------------------------------- configuration


def _truthy(value: str | None, *, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() not in ("0", "false", "no", "off")


def enabled() -> bool:
    """True when the ledger is on for this process (``KM_GATEWAY_LEDGER``, default on)."""
    global _enabled
    if _enabled is None:
        _enabled = _truthy(os.environ.get("KM_GATEWAY_LEDGER"), default=True)
    return _enabled and not _disabled


def disabled() -> bool:
    """True once this process has permanently given up writing (see the module docstring)."""
    return _disabled


def ledger_dir() -> Path:
    """The ledger root (``KM_GATEWAY_LEDGER_DIR``, default :data:`DEFAULT_DIR`)."""
    global _dir
    if _dir is None:
        _dir = Path(os.environ.get("KM_GATEWAY_LEDGER_DIR") or DEFAULT_DIR)
    return _dir


def reset() -> None:
    """Drop buffered state and re-read the environment. Tests, and process start."""
    global \
        _dropped, \
        _failures, \
        _disabled, \
        _enabled, \
        _dir, \
        _last_flush, \
        _giveups, \
        _refused, \
        _refusal_logged
    with _lock:
        _buffer.clear()
        _dropped = 0
        _failures = 0
        _disabled = False
        _enabled = None
        _dir = None
        _last_flush = time.monotonic()
        _giveups = 0
        _refused = 0
        _refusal_logged = False


def refuse_default_in_process() -> None:
    """Mark this process as one whose records must never reach the default / production root (D-890 (b))."""
    global _refuse_default_in_process
    _refuse_default_in_process = True


def refuses_default_root(root: Path) -> bool:
    """True when :data:`REFUSE_DEFAULT_ENV` is set (or this process built an injected-transport client) and ``root``
    resolves to the current :data:`DEFAULT_DIR` or to :data:`PRODUCTION_DIR` (OI-1118).

    Read from the environment on every call (not cached): a test may change it. Paths are compared resolved, so a
    trailing slash or a symlink to the default root is still the default root."""
    if not (
        _refuse_default_in_process or _truthy(os.environ.get(REFUSE_DEFAULT_ENV), default=False)
    ):
        return False
    try:
        got = Path(root).resolve()
        return got in (Path(DEFAULT_DIR).resolve(), Path(PRODUCTION_DIR).resolve())
    except Exception:  # noqa: BLE001 — an unresolvable path is refused rather than risked
        return True


def refused_total() -> int:
    """Records this process refused to write into its default root (OI-1118; see :data:`REFUSE_DEFAULT_ENV`)."""
    return _refused


def buffered() -> int:
    """Records currently held in memory (tests / diagnostics)."""
    return len(_buffer)


def giveups_total() -> int:
    """Flushes that GAVE UP on :data:`_lock` rather than block (OI-322). Diagnostics.

    Non-zero means this process hit the rare window in which SIGTERM landed inside
    ``record_attempt``'s critical section; the buffer at that moment was dropped and counted.
    """
    return _giveups


def dropped_total() -> int:
    """Records dropped since the last one that was KEPT (i.e. not yet disclosed)."""
    return _dropped


# --------------------------------------------------------------------------- classification


def classify_status(status: int) -> str:
    """``ok`` for 2xx, ``status`` otherwise. The code itself is recorded separately."""
    return "ok" if 200 <= int(status) < 300 else "status"


def classify_exception(exc: BaseException) -> str:
    """``timeout`` for an httpx timeout, ``transport`` for any other transport failure.

    Imported lazily-by-name rather than by isinstance against a hard httpx import so this
    module stays usable (and testable) without the transport library resolving first.
    """
    import httpx

    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.TransportError):
        return "transport"
    return "transport"


def error_name(exc: BaseException) -> str:
    """The ONLY sanctioned way to put an exception in a record: its TYPE NAME (T10-DA-1).

    Never ``str(exc)``. httpx exception text routinely carries the full request URL, and a
    gateway URL plus key material is exactly the kind of thing a diagnostics file must not
    accumulate on disk.
    """
    return type(exc).__name__


def upstream_headers(headers: Any) -> dict[str, str] | None:
    """Allowlisted ``x-litellm-*`` response headers, or None. Never the body, never all headers."""
    if headers is None:
        return None
    out: dict[str, str] = {}
    for name in UPSTREAM_HEADERS:
        try:
            value = headers.get(name)
        except Exception:  # noqa: BLE001 — telemetry must not break on an odd mapping
            value = None
        if value:
            out[name] = str(value)[:200]
    return out or None


# --------------------------------------------------------------------------- tagging


def validate_purpose(tag: str) -> str:
    """Return ``tag`` if it is a usable purpose slug, else raise ``ValueError`` (OI-363).

    Raised at the CALLER (client construction / block entry), never on the request path.
    """
    if not isinstance(tag, str) or _PURPOSE_RE.fullmatch(tag) is None:
        raise ValueError(
            f"gateway ledger purpose {tag!r} is not a lower-case slug [a-z0-9][a-z0-9_.-]{{0,63}}"
        )
    return tag


@contextmanager
def purpose(tag: str):
    """Tag every record written inside the block with ``tag`` (a ContextVar, so it is
    coroutine- and thread-local and restores on exit).

    ⚠ A ContextVar does NOT reach a ``ThreadPoolExecutor`` thread. A caller that fans requests
    out over a pool tags its CLIENT instead (``LLMClient(purpose=...)``, OI-363); an enclosing
    block, where it is visible, is more specific and wins over the client default.

    Exists so a *caller* can say why a request was issued when the worker instance does not
    (a one-off gate probe, an A/B arm driver, a re-extraction campaign). It is optional by
    design: with no tag at all the record still carries ``stage``/``instance`` from
    ``KM_WORKER_INSTANCE``, which is what makes this whole module deployable without editing a
    single call site.
    """
    token = _purpose.set(validate_purpose(tag))
    try:
        yield
    finally:
        _purpose.reset(token)


@contextmanager
def validated_purpose(tag: str):
    """Like :func:`purpose` but WITHOUT validation, for a tag already validated at its source
    (``LLMClient``'s constructor, OI-363). Used on the request path, so it can never raise there."""
    token = _purpose.set(tag)
    try:
        yield
    finally:
        _purpose.reset(token)


@contextmanager
def request_unit(unit: str | None):
    """Tag every record written inside the block with a work ``unit`` (OI-363).

    ``stage`` says WHICH WORKER asked; ``unit`` says WHAT ONE REQUEST WAS FOR. The distinction is
    the whole of OI-392's "unit: page / figure / chunk-batch / claim-batch / pair": one extract job
    issues many batch requests, and a per-request census that cannot say what a request covered
    cannot be turned into a cost model. Optional, like :func:`purpose` — an untagged record is
    still a record.
    """
    token = _unit.set(unit)
    try:
        yield
    finally:
        _unit.reset(token)


#: The prefix of an extract request unit (``km.claims.extract._unit_tag``) — single-homed here so
#: the writer and :func:`unit_class` cannot drift.
EXTRACT_UNIT_PREFIX = "extract:"


def unit_class(unit: str | None) -> str | None:
    """The CLASS of a work unit, for per-job aggregates that must stay small (XBATCH 6B).

    An extract request unit is ``extract:p<phase>:b<batch>:n<size>:<kind>[:s<seqs>]`` — unique per
    request, which is right for the per-attempt ledger and wrong for ``km.job_llm_usage.by_unit``
    (a 200-batch document would add 200 keys). Its class is ``extract:<kind>``. Any other unit
    (``cap_demo``'s per-page tag, a caller's free tag) is returned unchanged, so no existing
    per-job reading moves.
    """
    if not unit or not unit.startswith(EXTRACT_UNIT_PREFIX):
        return unit
    parts = unit.split(":")
    if len(parts) >= 5 and parts[4]:
        return f"{EXTRACT_UNIT_PREFIX}{parts[4]}"
    return unit


@contextmanager
def request_context(*, doc_id: str | None, job_id: int | None):
    """Tag every record written inside the block with the document and job it belongs to.

    This is what makes the ledger JOINABLE (OI-363/OI-392). Set once per job by
    ``km.common.llm.LLMClient`` from its ``DispatchContext``, so there is exactly one writer and no
    call site changes. A record written outside any job (a CLI probe, an eval driver) carries
    ``None`` for both and is partitioned out by every reader that needs a document.
    """
    token = _doc_job.set((doc_id, job_id))
    try:
        yield
    finally:
        _doc_job.reset(token)


def _instance_fields() -> tuple[str | None, str | None]:
    """``(instance, stage)`` from ``KM_WORKER_INSTANCE`` (e.g. ``extract-11`` -> ``extract``).

    ``km-workers@.service`` exports ``%i`` as ``KM_WORKER_INSTANCE`` for all 45 workers, so the
    stage attribution OI-179 asks for ("request purpose/stage tag") is already in the process
    environment. That is why this lane needs no edit in extract.py / ocr.py / embed.py.
    """
    inst = os.environ.get("KM_WORKER_INSTANCE") or None
    if inst is None:
        return None, None
    return inst, inst.rsplit("-", 1)[0] if "-" in inst else inst


# --------------------------------------------------------------------------- write path


def record_attempt(
    *,
    model: str,
    route: str,
    outcome: str,
    attempt: int,
    attempts_total: int,
    final: bool,
    latency_ms: float,
    status: int | None = None,
    ttft_ms: float | None = None,
    ttfb_ms: float | None = None,
    error: str | None = None,
    req_bytes: int | None = None,
    resp_bytes: int | None = None,
    upstream: dict[str, str] | None = None,
    stream: bool = False,
    finish_reason: str | None = None,
    stop_reason: str | None = None,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    busy_ms: float | None = None,
    wait_ms: float | None = None,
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
) -> bool:
    """Buffer ONE attempt record. Never raises; returns True when the record was kept.

    ``attempt`` is 0-based and ``final`` marks the attempt whose result the caller actually
    got, so a reader can compute both "how many attempts did this system make" and "how many
    calls did the system observe" from the same rows without either being an estimate.
    OI-1168 (lane s147-wa5): an ok row can be NOT final — the D-IMPL-13 empty-'length' first send the client re-sends
    (``km.common.llm._ResendLink``); its completion tokens are engine work that a sum over final rows omits.

    XBATCH 6A (session 120, R-120-4): ``finish_reason``/``stop_reason``/``prompt_tokens``/
    ``completion_tokens`` are the call's OUTCOME (the native finish reason, as
    ``LLMClient._finish_signals`` reads it), and ``busy_ms``/``wait_ms`` its SERVICE time — grant
    to forward end, and start to grant (the dispatcher queue wait ``latency_ms`` includes). All
    six are always present in the record and null when unknown; a non-scalar value books null.

    Plan TIMEOUT row 1e (session 123): ``engine`` (the engine the dispatcher PLACED the attempt
    on — null outside admit mode), ``max_tokens`` (the attempt's posted budget) and the deadline
    scalars ``deadline_kind`` (derived | fixed), ``deadline_timeout_s``, ``deadline_rate_tps``,
    ``deadline_rate_n`` (the sample count, or the NEGATED age of a last_full_load rate),
    ``deadline_source`` (full_load | last_full_load | cold | short_budget | disabled) and
    ``deadline_ceiling_bound`` (the derived T exceeded the gateway mirror — a PRE-SEND signal).
    Always present, null when unknown (an embedding, a stream, a dark client).

    Plan WATCH Row 4 commit 4 (R-122-16 signal 2): ``cut_screen`` — the length-cut screen's
    ENUM verdict (repetition | low-entropy | none | unscreened, plus incrementing-drift on an
    extract request unit since R-143-61; ``LLMClient._cut_screen``), set
    only on an ok non-stream chat attempt whose native finish reason is ``length``. Always
    present, null otherwise; type-checked like ``finish_reason`` (never body text).
    R-143-61: ``cut_screen_run_tokens`` — on an extract-unit length row only, the extraction
    screen's longest low-novelty run in word tokens (``LLMClient._extract_cut_screen``); a
    non-negative int, null otherwise; type-checked like ``completion_tokens``.

    WA-5 (OI-1173, R-147-9): ``content_chars``, ``loop_period_chars``, ``loop_period_tokens``, ``loop_repeats`` and
    ``loop_chars`` — on an ok non-stream chat attempt whose native finish reason is ``length`` or ``repetition``, the
    content's length and the verbatim loop at its end (``LLMClient._outcome_fields``, ``km.common.llm.tail_loop``);
    non-negative ints, null otherwise. ``capture_id`` — the local-only body copy's file name (``CAPTURE_ID_RE``), null
    otherwise. D-1656: ``reply_parse`` — on every ok non-stream reply of an extract request unit, the parse outcome
    (:data:`REPLY_PARSE` members only), null otherwise. Always present.
    """
    try:
        if not enabled():
            return False
        if outcome not in OUTCOMES:
            logger.error("gateway_ledger: refused unknown outcome %r for %s", outcome, model)
            return False
        global _dropped
        instance, stage = _instance_fields()
        doc_job = _doc_job.get()
        now = time.time()
        rec: dict[str, Any] = {
            "ts": _dt.datetime.fromtimestamp(now, tz=_dt.UTC).isoformat(timespec="milliseconds"),
            "epoch": round(now, 3),
            "pid": os.getpid(),
            "host": _hostname(),
            "instance": instance,
            "stage": stage,
            "purpose": _purpose.get(),
            # OI-363: the join keys and the work unit. Always present (null when unknown) — a
            # forensics file whose columns appear and vanish is materially worse to work with.
            "doc_id": doc_job[0],
            "job_id": doc_job[1],
            "unit": _unit.get(),
            "model": model,
            "route": route,
            "stream": bool(stream),
            "outcome": outcome,
            "status": None if status is None else int(status),
            "attempt": int(attempt),
            "attempts_total": int(attempts_total),
            "final": bool(final),
            "latency_ms": round(float(latency_ms), 2),
            "ttfb_ms": None if ttfb_ms is None else round(float(ttfb_ms), 2),
            "ttft_ms": None if ttft_ms is None else round(float(ttft_ms), 2),
            "error": error,
            "req_bytes": req_bytes,
            "resp_bytes": resp_bytes,
            "upstream": upstream,
            # XBATCH 6A (R-120-4): the call's outcome (scalars, never body text) and its
            # SERVICE time. Always present, null when unknown.
            "finish_reason": _reason_or_none(finish_reason),
            "stop_reason": _reason_or_none(stop_reason),
            "prompt_tokens": _count_or_none(prompt_tokens),
            "completion_tokens": _count_or_none(completion_tokens),
            "busy_ms": _ms_or_none(busy_ms),
            "wait_ms": _ms_or_none(wait_ms),
            # Plan TIMEOUT row 1e: the placed engine + the attempt's budget and deadline.
            "engine": _reason_or_none(engine),
            "max_tokens": _count_or_none(max_tokens),
            "deadline_kind": deadline_kind if deadline_kind in DEADLINE_KINDS else None,
            # The SAME digits km.common.deadline.Limits.ledger_fields() rounds to, so the row
            # and an exception's .km_deadline payload agree byte for byte.
            "deadline_timeout_s": _float_or_none(deadline_timeout_s, 3),
            "deadline_rate_tps": _float_or_none(deadline_rate_tps, 4),
            "deadline_rate_n": _float_or_none(deadline_rate_n, 1),
            "deadline_source": deadline_source if deadline_source in DEADLINE_SOURCES else None,
            "deadline_ceiling_bound": (
                deadline_ceiling_bound if isinstance(deadline_ceiling_bound, bool) else None
            ),
            # Plan WATCH Row 4 commit 4: the length-cut screen verdict (an enum, never text).
            "cut_screen": _reason_or_none(cut_screen),
            # R-143-61: the extraction screen's run length (an int, never text); null elsewhere.
            "cut_screen_run_tokens": _count_or_none(cut_screen_run_tokens),
            # WA-5 (R-147-9): the abnormal end's content length and tail loop (ints, never text) and the name of its
            # local-only body copy; null on every other row.
            "content_chars": _count_or_none(content_chars),
            "loop_period_chars": _count_or_none(loop_period_chars),
            "loop_period_tokens": _count_or_none(loop_period_tokens),
            "loop_repeats": _count_or_none(loop_repeats),
            "loop_chars": _count_or_none(loop_chars),
            # D-1656: the extraction reply's parse outcome (a closed enum, never text)
            "reply_parse": reply_parse if reply_parse in REPLY_PARSE else None,
            "capture_id": (
                capture_id
                if isinstance(capture_id, str) and CAPTURE_ID_RE.fullmatch(capture_id)
                else None
            ),
            # OI-1323 (a5): the pause slept BEFORE this attempt (ms; null on a first attempt / unknown).
            "backoff_ms": _ms_or_none(backoff_ms),
            "dropped_since_last": 0,
        }
        with _lock:
            if len(_buffer) >= MAX_BUFFER:
                _dropped += 1
                return False
            rec["dropped_since_last"] = _dropped
            _dropped = 0
            _buffer.append(rec)
            due = (
                len(_buffer) >= FLUSH_EVERY or (time.monotonic() - _last_flush) >= FLUSH_INTERVAL_S
            )
        if due:
            flush()
        _register_atexit()
        return True
    except Exception as exc:  # noqa: BLE001 — telemetry must never break a model call
        logger.error("gateway_ledger.record_attempt failed (swallowed): %s", exc)
        return False


#: D-1656: the closed vocabulary of ``reply_parse`` (``km.common.llm.LLMClient._reply_parse``)
REPLY_PARSE = frozenset({"parsed", "empty", "did-not-parse", "no-chunks"})

#: WA-5: the only shape a ``capture_id`` may take (``<epoch ms>-<pid>-<seq>``, ``km.common.llm.write_runaway_capture``):
#: a file NAME, so a buggy caller can never carry text (or a path) through the column.
CAPTURE_ID_RE = re.compile(r"[0-9]{10,16}-[0-9]{1,10}-[0-9]{1,10}")

#: The longest finish/stop reason a record will carry. vLLM/LiteLLM reasons are short tokens
#: ("stop", "length", "repetition", "repetition_detected"); anything longer is not a reason and
#: is refused to null, so a buggy caller can never carry body text through these columns.
MAX_REASON_LEN = 64


def _reason_or_none(value: object) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= MAX_REASON_LEN:
        return value
    return None


def _count_or_none(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _float_or_none(value: object, ndigits: int) -> float | None:
    if isinstance(value, int | float) and not isinstance(value, bool):
        return round(float(value), ndigits)
    return None


def _ms_or_none(value: object) -> float | None:
    if isinstance(value, int | float) and not isinstance(value, bool):
        return round(float(value), 2)
    return None


_hostname_cache: str | None = None


def _hostname() -> str:
    global _hostname_cache
    if _hostname_cache is None:
        try:
            _hostname_cache = socket.gethostname()
        except Exception:  # noqa: BLE001
            _hostname_cache = "unknown"
    return _hostname_cache


def sigterm_flush_and_die(signum: int, frame: object) -> None:
    """Flush, then die of SIGTERM exactly as if we had never been here (OI-322).

    PUBLIC since plan OUTAGE Row 4: a ``km worker`` installs its own SIGTERM handler FIRST
    (``km.orchestrator.stop``), so :func:`install_sigterm_flush` declines there, and the worker
    handler DELEGATES to this function whenever a stop is not free (a forward in flight, or no
    hold) — the flush and the SIGTERM death are reached exactly as before.

    Two properties are load-bearing:

    * it NEVER blocks — :func:`flush` is called with :data:`SIGTERM_LOCK_TIMEOUT_S`, so the
      SIGTERM-inside-``record_attempt`` window costs a counted drop, never a hung worker;
    * it NEVER swallows the signal — the default disposition is restored and re-raised, so the
      process exits with the SIGTERM status systemd expects. A handler that returned normally here
      would turn a telemetry fix into a worker that will not stop, which is far worse than the
      lost records it was written to save.
    """
    try:
        flush(lock_timeout_s=SIGTERM_LOCK_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 — a dying process must not raise out of a handler
        logger.error("gateway_ledger: SIGTERM flush failed (swallowed): %s", exc)
    finally:
        try:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            os.kill(os.getpid(), signal.SIGTERM)
        except Exception:  # noqa: BLE001 — nothing useful is left to do
            os._exit(143)  # 128 + SIGTERM, the status the default disposition would have given


#: The pre-Row-4 private name, kept so the ledger's own install path reads unchanged.
_sigterm_flush = sigterm_flush_and_die


def install_sigterm_flush() -> bool:
    """Install :func:`_sigterm_flush` if it is safe to. Returns True when it was installed.

    ``atexit`` handlers DO NOT RUN under SIGTERM, which is how a drain shorter than the flush
    window lost every buffered record (OI-322, measured at A8 D2: ``figure_calls: 2`` against
    ``exported_figures_total: 6``). This is the missing half of :func:`_register_atexit`.

    Two refusals, both deliberate:

    * **only when the current disposition is** ``SIG_DFL`` — ``km-api`` runs under uvicorn, which
      installs its own SIGTERM handler for graceful shutdown, and a telemetry module that stole it
      would break the server's shutdown to save a diagnostics file;
    * **only on the main thread** — ``signal.signal`` raises ``ValueError`` anywhere else, and this
      module is called from extract's 16 fan-out threads.

    Idempotent, and never raises: it is reached from the write path.
    """
    global _sigterm_installed
    if _sigterm_installed:
        return False
    try:
        if threading.current_thread() is not threading.main_thread():
            return False
        if signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL:
            return False
        signal.signal(signal.SIGTERM, _sigterm_flush)
        _sigterm_installed = True
        return True
    except Exception as exc:  # noqa: BLE001 — telemetry must never break its caller
        logger.warning("gateway_ledger: SIGTERM handler not installed (swallowed): %s", exc)
        return False


def _register_atexit() -> None:
    global _atexit_registered
    if not _atexit_registered:
        _atexit_registered = True
        atexit.register(flush)
    # Beside atexit, never instead of it: atexit covers a clean interpreter exit, this covers the
    # signal systemd actually sends (OI-322). Cheap to re-call — it self-guards.
    install_sigterm_flush()


def _target_path(root: Path, when: _dt.datetime) -> Path:
    return root / when.strftime("%Y-%m-%d") / f"{_hostname()}-{os.getpid()}.jsonl"


def flush(lock_timeout_s: float | None = None) -> int:
    """Append every buffered record to today's file. Never raises; returns rows written.

    A FAILED flush DROPS its batch (counted) rather than retaining it: retaining records that
    cannot be written is how a telemetry buffer becomes the memory leak that kills the process
    it was meant to observe. After :data:`MAX_CONSECUTIVE_FAILURES` the process self-disables.

    ``lock_timeout_s`` bounds the wait for :data:`_lock` instead of blocking on it, and is used by
    exactly one caller: the SIGTERM handler (OI-322 / review MAJOR-4). :data:`_lock` is a plain,
    NON-reentrant lock that :func:`record_attempt` holds while it appends, and CPython runs signal
    handlers on the main thread between bytecodes — including inside that critical section. A
    handler that blocked there would deadlock the very worker it exists to flush: the process would
    never exit, systemd would wait out ``TimeoutStopSec`` and SIGKILL it, and the buffer would be
    lost anyway. So on timeout this GIVES UP — counting the give-up and disclosing the buffered
    records as dropped, the module's existing contract for a flush that could not happen — rather
    than trading a rare record loss for a guaranteed hung stop.

    ``None`` (the default, every ordinary caller) blocks exactly as before.
    """
    global _dropped, _failures, _disabled, _last_flush, _giveups, _refused, _refusal_logged
    if lock_timeout_s is None:
        _lock.acquire()
    elif not _lock.acquire(timeout=lock_timeout_s):
        # No lock, so _dropped cannot be touched safely and len(_buffer) is a racing read taken
        # only for the log line. Counting the give-up is the durable disclosure.
        _giveups += 1
        logger.error(
            "gateway_ledger: flush GAVE UP on the buffer lock after %.1fs (~%d record(s) dropped). "
            "This is the SIGTERM-inside-record_attempt window; the alternative is a hung stop.",
            lock_timeout_s,
            len(_buffer),
        )
        return 0
    try:
        if not _buffer:
            _last_flush = time.monotonic()
            return 0
        batch = list(_buffer)
        _buffer.clear()
        _last_flush = time.monotonic()
    finally:
        _lock.release()
    try:
        root = ledger_dir()
        if refuses_default_root(root):
            with _lock:
                _refused += len(batch)
                first = not _refusal_logged
                _refusal_logged = True
            if first:
                logger.warning(
                    "gateway_ledger: %s is set and the ledger resolves to the default root %s: records are dropped, "
                    "not written (OI-1118; set KM_GATEWAY_LEDGER_DIR to a run-scoped directory to keep them).",
                    REFUSE_DEFAULT_ENV,
                    root,
                )
            return 0
        path = _target_path(root, _dt.datetime.now(tz=_dt.UTC))
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = "".join(json.dumps(rec, ensure_ascii=False, default=str) + "\n" for rec in batch)
        # One O_APPEND write per flush. Single-writer per file (the name carries host+pid), so
        # interleaving is impossible by construction rather than by relying on PIPE_BUF.
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(payload)
        _failures = 0
        return len(batch)
    except Exception as exc:  # noqa: BLE001 — telemetry must never break its caller
        with _lock:
            _dropped += len(batch)
            _failures += 1
            give_up = _failures >= MAX_CONSECUTIVE_FAILURES
            if give_up:
                _disabled = True
        if give_up:
            logger.error(
                "gateway_ledger: DISABLED for this process after %d consecutive failed flushes "
                "(%s: %s). Per-request gateway outcomes are no longer being recorded here; the "
                "OI-179 census will be incomplete for this process's lifetime.",
                _failures,
                type(exc).__name__,
                exc,
            )
        else:
            logger.warning("gateway_ledger: flush failed (swallowed): %s", exc)
        return 0


# --------------------------------------------------------------------------- read path


def read(root: str | Path, *, since: str | None = None, until: str | None = None) -> Iterator[dict]:
    """Yield every record under ``root``, oldest day first. Malformed lines are skipped loudly.

    ``since``/``until`` are ``YYYY-MM-DD`` day-directory bounds (inclusive), so a campaign
    window can be selected without parsing every record in the tree.
    """
    root = Path(root)
    if not root.exists():
        return
    for day_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        if since and day_dir.name < since:
            continue
        if until and day_dir.name > until:
            continue
        for path in sorted(day_dir.glob("*.jsonl")):
            try:
                text = path.read_text(encoding="utf-8")
            except OSError as exc:
                logger.warning("gateway_ledger.read: unreadable %s: %s", path, exc)
                continue
            for lineno, line in enumerate(jsonl_lines(text), start=1):
                if not line.strip():
                    continue
                try:
                    yield json.loads(line)
                except ValueError:
                    # A torn last line (a process killed mid-write) is expected, not alarming;
                    # log it so a reader knows the tree is not pristine and move on.
                    logger.warning("gateway_ledger.read: malformed line %s:%d", path, lineno)


def census(records: Iterable[dict]) -> dict[str, Any]:
    """The OI-179 census: attempts by model × outcome, with the 408/499 split broken out.

    Returns ``{n_attempts, n_calls, dropped, complete, by_model, by_stage, latency,
    latency_by_model_stage, busy, busy_by_model_stage, finish_reasons, extract_nonok_split}``.

    ``extract_nonok_split`` (plan TIMEOUT row 4d, R-122-28 "B") is REPORT-ONLY: every NON-OK
    attempt on an extract engine (the row's ``engine``, else its ``model``) counted by
    :func:`breach_class` — ``gateway_408`` (the ONLY class the D-IMPL-327 cap-trim reading counts),
    ``client_read_timeout_derived`` (reported + the timeout-configuration alert, never a trim),
    ``client_read_timeout_fixed``, ``client_read_timeout_unknown`` (a row from before the deadline
    keys existed) and ``other``. A reader that counts every non-OK extract row would count the
    derived expiry; this split names the trigger population directly. No gate, no threshold.

    ``busy`` / ``busy_by_model_stage`` (XBATCH 6A, session 120, R-120-4) are the per-call SERVICE
    time (``busy_ms``, grant -> forward end) per model and per (model, caller), with ``p99_ms``
    and ``n_near_timeout`` (``busy_ms >= NEAR_TIMEOUT_MS``) beside the shared quantiles. Every
    attempt that carries a numeric ``busy_ms`` counts — NON-OK attempts included, because a timed
    out forward is exactly the sample a timeout-margin reading must see. A record without the key
    (an old ledger file, an exempt embed with no grant) contributes NO sample, never a zero, so a
    model whose records all pre-date 6A is ABSENT from ``busy``. ``finish_reasons`` counts each
    model's attempts by the booked ``finish_reason`` (``"none"`` when null or absent). The flat
    ``latency`` and its partition are untouched.

    ``latency_by_model_stage`` (OI-363) is the SAME samples as ``latency``, partitioned by the
    caller that issued them. E-final's I8 arm read ``extract_p50_ms`` per MODEL with no caller
    partition and no minimum n, and a legitimately fast workload sharing an alias (226 adjudication
    records at p50 337 ms on ``km-extract-2``, against 787 extract records at p50 342 ms on
    ``km-extract-1`` masked by the drain's 143,529 samples) read as a cache-replay STOP. A latency
    figure that moves as much with WHO CALLED as with what is being measured is not a measurement of
    the thing; this key is what lets a reader partition instead of infer. ``latency`` itself is
    deliberately unchanged, byte for byte, so no existing consumer moves.

    ``complete`` is False whenever any ``dropped_since_last`` was non-zero — the reader's
    obligation, inherited from OI-29 design §3.5: a count taken from a ledger that dropped
    records must be presented as a LOWER BOUND, never as the measurement. The run scorecard's
    "zero retries" line is the cautionary tale for what a silently-incomplete proxy does to a
    conclusion.
    """
    by_model: dict[str, dict[str, int]] = {}
    by_stage: dict[str, dict[str, int]] = {}
    latencies: dict[str, list[float]] = {}
    ms_latencies: dict[str, dict[str, list[float]]] = {}
    busies: dict[str, list[float]] = {}
    ms_busies: dict[str, dict[str, list[float]]] = {}
    finish_reasons: dict[str, dict[str, int]] = {}
    extract_split: dict[str, dict[str, int]] = {}
    n_attempts = 0
    n_calls = 0
    n_replayed = 0
    dropped = 0
    for rec in records:
        dropped += int(rec.get("dropped_since_last") or 0)
        if rec.get("outcome") == "replayed":
            # OI-1323 (b): saved work, counted APART — no attempt, no call, no latency / busy sample
            n_replayed += 1
            model = str(rec.get("model") or "unknown")
            stage = _census_key(rec)
            by_model.setdefault(model, {})["replayed"] = (
                by_model.setdefault(model, {}).get("replayed", 0) + 1
            )
            by_stage.setdefault(stage, {})["replayed"] = (
                by_stage.setdefault(stage, {}).get("replayed", 0) + 1
            )
            continue
        n_attempts += 1
        if rec.get("final"):
            n_calls += 1
        outcome = str(rec.get("outcome") or "unknown")
        status = rec.get("status")
        key = f"status_{status}" if outcome == "status" and status is not None else outcome
        model = str(rec.get("model") or "unknown")
        stage = _census_key(rec)
        by_model.setdefault(model, {})[key] = by_model.setdefault(model, {}).get(key, 0) + 1
        by_stage.setdefault(stage, {})[key] = by_stage.setdefault(stage, {}).get(key, 0) + 1
        lat = rec.get("latency_ms")
        if isinstance(lat, int | float):
            latencies.setdefault(model, []).append(float(lat))
            # OI-363: the SAME samples, additionally partitioned by caller. The flat `latency`
            # above is byte-unchanged so `score_f_efinal.py`'s extract_p50_ms and the
            # `km gateway-census` table do not move.
            ms_latencies.setdefault(model, {}).setdefault(stage, []).append(float(lat))
        # XBATCH 6A: service time + finish reason. A bool is not a duration (isinstance(True,
        # int) is True), so it is refused like any other non-number.
        busy = rec.get("busy_ms")
        if isinstance(busy, int | float) and not isinstance(busy, bool):
            busies.setdefault(model, []).append(float(busy))
            ms_busies.setdefault(model, {}).setdefault(stage, []).append(float(busy))
        reason = rec.get("finish_reason")
        reason_key = reason if isinstance(reason, str) and reason else "none"
        reasons = finish_reasons.setdefault(model, {})
        reasons[reason_key] = reasons.get(reason_key, 0) + 1
        klass = breach_class(rec)
        engine_key = str(rec.get("engine") or model)
        if klass is not None and engine_key.startswith(EXTRACT_ENGINE_PREFIX):
            split = extract_split.setdefault(engine_key, {})
            split[klass] = split.get(klass, 0) + 1
    latency = {model: _quantiles(values) for model, values in latencies.items()}
    latency_by_model_stage = {
        model: {stage: _quantiles(values) for stage, values in stages.items()}
        for model, stages in ms_latencies.items()
    }
    return {
        "n_attempts": n_attempts,
        "n_calls": n_calls,
        "n_replayed": n_replayed,
        "dropped": dropped,
        "complete": dropped == 0,
        "by_model": by_model,
        "by_stage": by_stage,
        "latency": latency,
        "latency_by_model_stage": latency_by_model_stage,
        "busy": {model: _busy_quantiles(values) for model, values in busies.items()},
        "busy_by_model_stage": {
            model: {stage: _busy_quantiles(values) for stage, values in stages.items()}
            for model, stages in ms_busies.items()
        },
        "finish_reasons": finish_reasons,
        "extract_nonok_split": extract_split,
    }


#: Plan TIMEOUT row 4d: which engines the cap-trim reading is about (D-IMPL-327 is the EXTRACT cap).
EXTRACT_ENGINE_PREFIX = "km-extract"


def breach_class(rec: dict) -> str | None:
    """A ledger ROW's breach class (plan TIMEOUT row 4d) — the row-level twin of
    ``km.common.deadline.breach_view``'s ``breach`` field. None for an OK row.

    ``gateway_408`` = outcome "status" with status 408 (classify_status books a 408 as "status",
    never "timeout"); ``client_read_timeout_<kind>`` = outcome "timeout" with error "ReadTimeout",
    split by the row's ``deadline_kind``; anything else non-OK is ``other``.
    """
    outcome = rec.get("outcome")
    if outcome == "ok":
        return None
    if outcome == "status" and rec.get("status") == 408:
        return "gateway_408"
    if outcome == "timeout" and rec.get("error") == "ReadTimeout":
        kind = rec.get("deadline_kind")
        return (
            f"client_read_timeout_{kind}"
            if kind in DEADLINE_KINDS
            else "client_read_timeout_unknown"
        )
    return "other"


def _census_key(rec: dict) -> str:
    """The caller key a record is censused under (OI-363): the worker ``stage`` when there is
    one, else ``purpose:<tag>``, else ``unknown``. A purpose is namespaced so it can never merge
    into a worker stage's population."""
    stage = rec.get("stage")
    if stage:
        return str(stage)
    tag = rec.get("purpose")
    if tag:
        return f"{PURPOSE_KEY_PREFIX}{tag}"
    return "unknown"


def _quantiles(values: list[float]) -> dict[str, Any]:
    """p50/p95/max over one sample set. Single-homed so the flat and partitioned readings cannot
    disagree by arithmetic — only by population, which is the point of having both."""
    values = sorted(values)
    return {
        "n": len(values),
        "p50_ms": values[len(values) // 2],
        "p95_ms": values[min(len(values) - 1, int(len(values) * 0.95))],
        "max_ms": values[-1],
    }


def _busy_quantiles(values: list[float]) -> dict[str, Any]:
    """:func:`_quantiles` plus the two timeout-watch readings (XBATCH 6A): ``p99_ms`` and
    ``n_near_timeout``. A SEPARATE helper so the latency blocks stay byte-unchanged.

    ``p99_ms`` is nearest-rank-ish (``ordered[int(n * 0.99)]``, the same convention as
    :func:`_quantiles`' p95) and REPORT-ONLY: for n <= 100 it equals ``max_ms``, so on a small-n
    census a p99 equal to the max is the arithmetic, not a tail reading (review r1 NIT-3)."""
    out = _quantiles(values)
    ordered = sorted(values)
    out["p99_ms"] = ordered[min(len(ordered) - 1, int(len(ordered) * 0.99))]
    out["n_near_timeout"] = sum(1 for v in ordered if v >= NEAR_TIMEOUT_MS)
    return out


def prune_plan(root: str | Path, *, keep_days: int, today: str | None = None) -> list[Path]:
    """The day directories :func:`prune` WOULD remove, oldest first. Removes nothing.

    Single-homed with :func:`prune` on purpose: a dry-run that recomputes the horizon in its
    own arithmetic is a dry-run that can disagree with the thing it previews.
    """
    root = Path(root)
    if not root.exists() or keep_days < 1:
        return []
    end = _dt.date.fromisoformat(today) if today else _dt.datetime.now(tz=_dt.UTC).date()
    horizon = (end - _dt.timedelta(days=keep_days - 1)).isoformat()
    doomed: list[Path] = []
    for day_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        try:
            _dt.date.fromisoformat(day_dir.name)
        except ValueError:
            logger.warning("gateway_ledger.prune: skipping non-day directory %s", day_dir)
            continue
        if day_dir.name < horizon:
            doomed.append(day_dir)
    return doomed


def prune(root: str | Path, *, keep_days: int, today: str | None = None) -> int:
    """Delete day directories older than the ``keep_days``-day window. Returns dirs removed.

    The RETENTION CARRIER (a timer) is still a deploy decision — see the lane-GL patch file's
    P4 — but the operator surface exists: ``km gateway-prune``, dry-run by default. Called by
    hand it is safe: it only ever removes whole day directories whose name sorts below the
    horizon, so a malformed directory name is skipped rather than guessed at.
    """
    removed = 0
    for day_dir in prune_plan(root, keep_days=keep_days, today=today):
        shutil.rmtree(day_dir, ignore_errors=True)
        removed += 1
    return removed
