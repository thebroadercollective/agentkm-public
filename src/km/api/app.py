"""FastAPI backend: `POST /ingest/upload` (Wave 3a Task 14, renamed per Design
§8 in Wave 3b Task 4), `GET /healthz`, and the `/auth` routes (Wave 3b).

Upload requires an authenticated ADMIN (`require_admin`, OI-850); the upload contract
itself (addendum M33) is unchanged: the
multipart body is parsed STREAMING off the wire (python_multipart's push
parser over `request.stream()`) with the file part written directly to a
spool directory ON THE RAW FILESYSTEM (`<raw>/.upload/…`) — never buffered
by the framework into the system tempdir, each byte written exactly once
(T14-DA-1) — renamed into place, then handed to
`km.ingest.intake.ingest_path` (raw store + documents row + identify job in
one transaction). Anything over `intake.upload_limit_mb` gets HTTP 413 with
the limit named in the body: a Content-Length precheck dependency (ordered
AFTER `require_admin`, so unauthenticated callers get 401, non-admins 403, and neither learns the
configured limit — T4-DA-1) rejects declared-oversized bodies without reading
them, and the streaming loop's byte counter aborts a chunked (no
Content-Length) body the moment it crosses the limit, so at most one
read-chunk past the limit ever lands on disk. A
failed or oversized upload never leaves a file outside the spool dir, and
the spool entry itself is removed on every exit path.
"""

from __future__ import annotations

import shutil
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, BinaryIO

from fastapi import Depends, FastAPI, HTTPException, Request
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import MultipartParser, parse_options_header
from sqlalchemy import Engine

from km.common import embed_health
from km.common.config import Config, cfg_value, effective_config, load_config
from km.common.db import make_engine

if TYPE_CHECKING:
    from python_multipart.multipart import MultipartCallbacks

UPLOAD_PATH = "/ingest/upload"  # Design §8 path (Wave 3b Task 4 rename from /upload)

# km.source_type enum values (migration 0001) — mirrors km.cli.main.SOURCE_TYPES.
_SOURCE_TYPES = frozenset(
    {
        "contract",
        "standard",
        "techdoc",
        "textbook",
        "paper",
        "email",
        "chat",
        "code",
        "spreadsheet",
        "html",
        "other",
    }
)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """Startup/shutdown. Startup actions: OI-201 boot check + OI-221 serving posture log +
    the OI-394 query-language lever resolve. Shutdown: the gateway-ledger flush (session 116, F1)."""
    # OI-527 (a): km-api is a production process — embed telemetry may write the production DB.
    embed_health.declare_production_writer("km-api")
    _degradations_boot_check()
    _spa_boot_check()
    _query_language_boot_check()
    _composer_lever_boot_check()
    _keyword_lever_boot_check()
    _pool_lever_boot_check()
    _rerank_boot_check()
    _chunk_lever_boot_check()
    _search_header_boot_check()
    _tension_lever_boot_check()
    _ruling_lever_boot_check()
    try:
        yield
    finally:
        _flush_gateway_ledger()


def _flush_gateway_ledger() -> None:
    """Session 116 lane MON (finding F1): write km-api's buffered gateway-ledger records at SHUTDOWN.

    ``gateway_ledger.install_sigterm_flush`` declines under uvicorn (its own SIGTERM handler is installed), and uvicorn's
    graceful shutdown restores SIG_DFL and re-raises SIGTERM after serving, so the module's ``atexit`` flush never runs:
    up to FLUSH_EVERY - 1 /ask records were lost at every restart. The lifespan exit is the shutdown point uvicorn does
    run. Never raises — a telemetry flush must not break the server's stop."""
    try:
        from km.common import gateway_ledger

        gateway_ledger.flush()
    except Exception:  # noqa: BLE001 — shutdown must complete whatever the ledger does
        import logging

        logging.getLogger(__name__).warning(
            "gateway ledger shutdown flush failed (swallowed)", exc_info=True
        )


# OI-221 (session 37, Fable review MUST-FIX 2): /docs, /redoc and /openapi.json are
# DISABLED — the API is LAN-bound and openapi.json would hand any unauthenticated LAN
# caller the complete route map including every /admin route. The frontend never uses
# them; developers read the code.
app = FastAPI(
    title="KM API",
    version="0.1",
    lifespan=_lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

# OI-221: SPA navigation middleware — MUST wrap before routing so browser navigations
# to paths that byte-collide with API routes (/pages/:id, /admin, /review, /tensions,
# /ask) get index.html instead of a 401/404 JSON body. See km.api.spa for the rule.
from km.api.spa import SPAMiddleware  # noqa: E402
from km.api.spa import boot_check as _spa_boot_check  # noqa: E402

app.add_middleware(SPAMiddleware)

# PUS-P4-H4 (CONTRACTS C-C 3.1): errors on a personal-scope route carry a FIXED body.
from km.api.errors import install_personal_error_handlers  # noqa: E402

install_personal_error_handlers(app)

# Auth (Wave 3b Task 4) + admin (Task 8). Imported AFTER `app` exists; deps.py
# resolves this module's engine/config lazily, so there is no import cycle.
from km.api.admin import router as _admin_router  # noqa: E402
from km.api.answer_stats import router as _answer_stats_router  # noqa: E402
from km.api.ask import router as _ask_router  # noqa: E402
from km.api.auth import UserCtx  # noqa: E402
from km.api.auth import router as _auth_router  # noqa: E402
from km.api.burnin import router as _burnin_router  # noqa: E402
from km.api.config import router as _config_router  # noqa: E402
from km.api.degradations import router as _degradations_router  # noqa: E402
from km.api.deps import require_admin  # noqa: E402
from km.api.disagreements import router as _disagreements_router  # noqa: E402
from km.api.endpoints import router as _endpoints_router  # noqa: E402
from km.api.entities import router as _entities_router  # noqa: E402
from km.api.entity_view import router as _entity_view_router  # noqa: E402
from km.api.health import router as _health_router  # noqa: E402
from km.api.pages import router as _pages_router  # noqa: E402
from km.api.probe import router as _probe_router  # noqa: E402
from km.api.reports import router as _reports_router  # noqa: E402
from km.api.review import router as _review_router  # noqa: E402
from km.api.saved import router as _saved_router  # noqa: E402
from km.api.store import router as _store_router  # noqa: E402
from km.api.tensions import router as _tensions_router  # noqa: E402
from km.api.users import router as _users_router  # noqa: E402
from km.api.verify import router as _verify_router  # noqa: E402
from km.api.weekly import router as _weekly_router  # noqa: E402

app.include_router(_auth_router)
app.include_router(_admin_router)
app.include_router(_ask_router)  # Wave 3b Task 10 (Phase-C bootstrap mount)
app.include_router(_probe_router)  # Wave 3b Task 11 (Phase-C bootstrap mount)
app.include_router(_review_router)  # Wave 4 Task 12 (Phase-C bootstrap mount)
app.include_router(_pages_router)  # Wave 5 Task 14 (page browse + topic touch)
app.include_router(_tensions_router)  # Wave 5 Task 14 (tension adjudication)
app.include_router(_entities_router)  # Wave 6a Task A2a (browse/graph/search)
app.include_router(_entity_view_router)  # s147-noview (the plain view of an entity without a page)
# Wave 6a Task B1 is the SOLE Phase-B editor of app.py: it pre-mounts ALL Phase-B routers
# (config + users authored here; reports/weekly/burnin are stubs B2/B3 fill) so B2/B3 only
# author their router bodies (Global constraint 13, Bootstrap mount rules).
app.include_router(_config_router)  # Wave 6a Task B1 (thresholds editor)
app.include_router(_users_router)  # Wave 6a Task B1 (can_adjudicate grant)
app.include_router(_reports_router)  # Wave 6a Task B2 (ingest trends + eval dashboard) — stub
app.include_router(_weekly_router)  # Wave 6a Task B3 (weekly report) — stub
app.include_router(_burnin_router)  # Wave 6a Task B3 (burn-in promotion) — stub
app.include_router(_degradations_router)  # OI-29 session B (silent-degradation surface)
app.include_router(_endpoints_router)  # OI-1346 (what each endpoint serves, as stated)
# E7. Both mount under the literal `/api` prefix the design names (§1.1, §2) — NOT under the
# `/admin` prefix the rest of the admin surface uses, which is why `/api` joins spa.API_PREFIXES
# and frontend/vite.config.ts's proxy list.
app.include_router(_health_router)  # E7 / OI-238 (self-health read — executes nothing)
app.include_router(_disagreements_router)  # E7 / OI-241 (human-vs-human disagreements)
# Session 138 lane L-B (R-138-12 UI overhaul): saved answers (B3) — `/saved` joins spa.API_PREFIXES + vite's list.
app.include_router(_saved_router)
# Session 138 lane L-B: admin answer-quality stats (B7 / OI-778) under the existing /admin prefix.
app.include_router(_answer_stats_router)
# Session 138 lane L-B (R-138-13): the km-verify second opinion (B8 / OI-785) — `/answers` joins the API prefix lists.
app.include_router(_verify_router)
# Session 142 lane pus-api (Personal User Stores; CONTRACTS C-C 3.3): the always-personal family `/me/store` —
# `/me` joins spa.API_PREFIXES and vite's list in the same merge (the pin of tests/unit/api/test_spa_serving.py).
app.include_router(_store_router)


def _query_language_boot_check() -> None:
    """OI-394 (Fable round 1, finding 4): RESOLVE ``[languages].query_detect_extra`` once, at
    boot, so a mistyped value fails the service LOUDLY here instead of 500-ing every ``/ask``.

    ``detect_query_language`` reads the lever per query through the process-lifetime cache, so
    a bad km.toml value raises ``ConfigError`` inside the request path — a service that starts
    healthy and then answers nothing. This is the same "fail at start, not at the first
    question" posture the workers take for ``KM_DISPATCH_URL``. Unlike the two checks above it
    deliberately does NOT swallow: a value the resolver refuses is a config defect the operator
    must see before the restart is called done.
    """
    from km.common.lang import query_detect_extra

    query_detect_extra()


def _keyword_lever_boot_check() -> None:
    """Session 111 lane r2 (redesign row 2): RESOLVE the km.toml-only keyword-arm levers
    (``[retrieval.redesign] keyword_*``) once, at boot — same deliberate non-swallowing posture as the
    query-language check. A code outside the capability table, a code the query detector cannot
    recognise, or an unknown ``keyword_mode`` must stop the service here,
    never 500 every ``/ask`` (R-110-17 (b'): "start-up refuses if the enabled set is not recognisable")."""
    from km.common.config import load_config
    from km.retrieval.keyword_langs import resolve_keyword_plan

    resolve_keyword_plan(load_config().toml)


def _pool_lever_boot_check() -> None:
    """OI-500 (session 113 lane L-FIX): RESOLVE redesign row 1's pool levers (``[retrieval.redesign] pool_mode`` and
    the ``pool_quota_<arm>`` keys — every quota under ``union_quotas``, only EXPLICITLY SET ones under ``rrf_truncate``)
    once, at boot — same deliberate non-swallowing posture as the checks above.

    Per ask the quotas are read only under ``union_quotas``, and ``pool_mode`` was reached at boot only through
    ``keyword_mode = "or_legs"``, so a mistyped value booted and then failed every ``/ask`` on the day of a flip
    (known-worse: ``eval/reports/session-113/lanes/fix/probes/p01_pool_mode_boot.base.log``).

    OI-533 complement (session 116 lane FX, controller decision (b)): the quotas are km.toml-only but the arm DEPTHS
    are admin-editable, and /ask reads the km.config-MERGED view — so a km.toml quota raise over a lower km.config depth
    row passed a km.toml-only check and then failed every /ask (``eval/reports/session-116/lanes/fx/probes/
    p02_boot_complement_gap.out``). After the km.toml resolve, the levers are resolved AGAIN on the merged view and a
    violation refuses boot. The DB being unreachable must never refuse boot (the ``upload_limit_mb`` degrade shape): the
    merged half is then SKIPPED with a logged warning naming the skip, and the km.toml-only resolve above still stands."""
    from km.common.config import load_config
    from km.retrieval.pool import resolve_pool_levers

    cfg = load_config()
    resolve_pool_levers(cfg.toml)
    try:
        with _engine_for(cfg).connect() as conn:
            merged = effective_config(conn, cfg.toml)
    except Exception as exc:  # noqa: BLE001 — an unreachable DB degrades to the km.toml-only check, never a refusal
        import logging

        logging.getLogger(__name__).warning(
            "pool lever boot check: merged view SKIPPED (DB unreachable; the km.toml-only resolve ran): %s",
            exc,
        )
        return
    try:
        resolve_pool_levers(merged)
    except ValueError as e:
        raise ValueError(f"pool levers on the merged view (km.toml + km.config): {e}") from e


def _rerank_boot_check() -> None:
    """Session 111 lane rr (RR PLAN rows 2-3): the reranker's km.toml-only settings, at boot.

    NETWORK-FREE by design — the model plane is down between sessions by rule and km-api up
    without it is normal posture, so NO identity is read here (that happens at the first
    rerank, and refuses an unregistered root there). What is checked is the repository's own
    configuration: the per-root ``[retrieval.rerank_by_model."<root>"]`` table carries a valid
    tau + query_mode for EVERY registered root and no row for an unknown one, and neither
    retired key (``retrieval.tau``, ``retrieval.rerank_translate_query``) is still in km.toml —
    an operator editing a retired key must not be silently ignored. Then every registered
    profile's tokenizer file (bge-m3, qwen3-reranker) must exist and is warmed. A fault stops
    km-api — so after this lands, `bash deploy/fetch-models.sh` (+ the Qwen3 tokenizer sha
    assertion) comes BEFORE any km-api restart (RR PLAN row 4 step 0).
    """
    from km.common.config import load_config
    from km.common.llm import warm_rerank_tokenizers
    from km.common.rerank_profiles import validate_rerank_config

    cfg = load_config()
    validate_rerank_config(cfg)
    # RR PLAN row 3 (+ OI-495): every registered profile's tokenizer FILE must exist, and each
    # is loaded ONCE here so no /ask pays the cold load. Still network-free.
    warm_rerank_tokenizers(cfg)


def _chunk_lever_boot_check() -> None:
    """Codesplit ROW 2 (OI-606, plan r2 MINOR-6): the km.toml-only ``[chunk] fence_split*`` keys at
    boot — a non-bool switch, a non-int count or a ``fence_split_carry_tokens`` < 1 (the no-carry
    instrument shape, built in process only) stops km-api, as the retired-key check does. km-api does
    not chunk; the check makes a bad km.toml loud at the first restart, not at the next chunk job."""
    from km.common.config import load_config
    from km.ingest.chunk import require_valid_fence_split_toml

    require_valid_fence_split_toml(load_config().toml)


def _search_header_boot_check() -> None:
    """OI-1156: a mistyped ``[search_header]`` key or value stops km-api here, never the first question."""
    from km.common.config import load_config
    from km.common.search_header import read_levers

    read_levers(load_config().toml)


def _tension_lever_boot_check() -> None:
    """R-133-10 (session 133, lane TOFF): RESOLVE the two km.toml-only tension levers
    (``[contradiction] producer_enabled`` / ``user_visible``, ``km.common.tension_levers``) once, at boot.
    A non-boolean value stops km-api here — never read as the default (an operator who wrote ``"false"``
    would ship the callouts ON while believing them hidden) and never 500 every ``/ask`` or entity read."""
    from km.common import tension_levers

    tension_levers.validate()


def _ruling_lever_boot_check() -> None:
    """R-143-76 / R-143-81 (lane s143-trustrule, review m5): RESOLVE the two km.toml-only ruling levers
    (``[strata] trusted_by_ruling`` / ``contradiction_release_by_ruling``) once, at boot. A bad list (not a list, an
    unknown or non-first-class code, a release for an untrusted language) stops km-api here — never read as "nobody
    trusted", which would mark ruling-trusted facts 'not yet verified' while the operator believes otherwise."""
    from km.claims.strata import validate_ruling_levers

    validate_ruling_levers()


def _composer_lever_boot_check() -> None:
    """W8-2 step 4: RESOLVE the km.toml-only ``[composer]`` levers once, at boot.

    Lane A1's ``page_only_regen`` and lane A4's ``reasoning`` / ``reasoning_max_tokens``.

    It is the ROLLBACK switch of a behavioural lever that enters an unrepeatable paired
    measurement, so a value that is not a boolean must stop the service here — never read as the
    default (an operator who wrote ``"false"`` would ship the fix ON while believing it off) and
    never 500 every ``/ask``. Same posture, and the same deliberate non-swallowing, as the
    query-language check above.
    """
    from km.common.config import load_config
    from km.common.prompts import validate_prompts_config
    from km.retrieval.ask import page_only_regen_enabled
    from km.retrieval.composer import citation_hold_id, reasoning_enabled, reasoning_max_tokens
    from km.retrieval.post_checks import citation_check_profile

    cfg = load_config()
    page_only_regen_enabled(cfg)
    # Session 145 (OI-779, R-145-29): the citation-hold addendum id resolves at boot — a value that
    # names no hold-*.md file must stop km-api here, never compose every answer without the addendum
    # while the operator believes it is in force.
    citation_hold_id(cfg)
    # W8-2 session 90 lane R: the per-endpoint prompt registry resolves here too, for the same
    # reason — a [prompts] section naming an unknown role, a non-table by_model or a prompt file
    # that is not in the tree must stop the service at boot. Discovering it at the first /ask
    # would ship the DEFAULT prompt under a stamp nobody is watching, on every answer, while the
    # operator believes a model-specific one is in force. No network read happens here: the
    # served identity is read lazily, per alias, at the composer.
    validate_prompts_config(cfg)
    # Session 141 (conversational Ask, scaffold review F4): the [conversation] section resolves at boot too, so a
    # malformed ruled limit stops km-api instead of shipping silently while the lever is dark.
    from km.conversation.config import conversation_config

    conversation_config(cfg)
    # W8-2 lane A4: the reasoning levers get the same boot resolution — a `reasoning = "true"`
    # that read as the default would ship a whole surge run in the wrong serving mode while the
    # operator believed the opposite, and the stamp on every answer row would say so falsely.
    reasoning_enabled(cfg)
    reasoning_max_tokens(cfg)
    # Session 111 redesign row 3: the KG arm's quota/pool-mode pair and its RRF weight resolve at boot, so a
    # union-less positive quota stops the service here instead of refusing every /ask.
    from km.retrieval.hybrid import kg_arm_weight, kg_bridge_mode, kg_pool_quota

    kg_pool_quota(cfg.toml)
    kg_arm_weight(cfg.toml)
    # Session 112 lane r3b: the cross-script bridge lever (refused on while the arm is off).
    kg_bridge_mode(cfg.toml)
    # Session 111 redesign row 4 (lane r4): selection / claim-table / coverage-line levers resolve at boot too.
    from km.retrieval.selection import resolve_row4_levers

    resolve_row4_levers(cfg.toml)
    # Session 90 lane P: the citation-check profile. It selects the deterministic guard every
    # `/ask` answer is judged by, so an unknown value must stop the service here rather than read
    # as the default (v1) while the operator believes v2 is in force, or vice versa.
    citation_check_profile(cfg)


def _degradations_boot_check() -> None:
    """OI-201 action (c): record an unexplained Postgres restart, ONCE, at API boot.

    On 2026-08-04 the OOM killer took the postmaster, the cluster was down ~9 minutes and
    nothing alerted — it was noticed as 906 connection-refused errors in an unrelated test
    gate. The API is the process that necessarily reconnects after such an event, which makes
    its startup the natural place to notice that the postmaster is not the one we last saw.

    Startup-only, never per request, and it cannot fail the boot: the check swallows its own
    errors and the writer never raises. Startup hooks do not fire for a bare
    ``TestClient(app)``, so the test suite does not write ledger rows as a side effect of
    importing the app.
    """
    from km.common.degradations.boot import check_unexplained_restart

    try:
        engine = _engine_for(load_config())
        with engine.connect() as conn:
            check_unexplained_restart(conn, engine=engine)
    except Exception as exc:  # noqa: BLE001 — telemetry must never stop the API coming up
        import logging

        logging.getLogger(__name__).warning("degradations boot check skipped: %s", exc)


# One long-lived engine per DSN (T14-DA-3): per-request `make_engine` built three
# throwaway pools per accepted upload and never disposed them. Keyed by URL so
# tests that repoint `load_config` still get a matching engine.
_ENGINES: dict[str, Engine] = {}


def _engine_for(cfg: Config) -> Engine:
    url = cfg.database_url
    if not url:
        raise RuntimeError("KM_DATABASE_URL is not set — cannot reach PostgreSQL.")
    engine = _ENGINES.get(url)
    if engine is None:
        engine = make_engine(cfg, role="api")
        _ENGINES[url] = engine
    return engine


def upload_limit_mb(toml: dict) -> int:
    """Effective `intake.upload_limit_mb` (admin-editable, M18): config table
    wins when reachable; km.toml value otherwise (the API must degrade, not
    crash, when the DB is down — /healthz still answers)."""
    try:
        with _engine_for(load_config()).connect() as conn:
            eff = effective_config(conn, toml)
    except Exception:
        eff = toml
    return int(cfg_value(eff, "intake.upload_limit_mb", default=500))


def _precheck_content_length(request: Request) -> int | None:
    """Fast-path 413 on the declared Content-Length — rejects an oversized
    upload before ANY body bytes are read. The streaming handler enforces the
    same limit byte-by-byte, which is what bounds chunked (no Content-Length)
    bodies. Returns the limit (MB) to reject with, or None to let the request
    through."""
    cl = request.headers.get("content-length")
    if cl is None or not cl.isdecimal():  # never isdigit: int('²') raises (D-581)
        return None
    limit_mb = upload_limit_mb(load_config().toml)
    if int(cl) > limit_mb * 1024 * 1024:
        return limit_mb
    return None


def _upload_size_guard(request: Request) -> None:
    """Route dependency: 413 on a declared-oversized body. Listed AFTER
    `require_admin` in the upload signature (FastAPI resolves dependencies in
    signature order), so unauthenticated callers get 401 and non-admins 403 first and the
    configured limit is never disclosed to them (T4-DA-1). No dependency here
    reads the body, so the 413 still precedes any body consumption."""
    limit_mb = _precheck_content_length(request)
    if limit_mb is not None:
        raise HTTPException(
            status_code=413,
            detail=f"upload exceeds intake.upload_limit_mb = {limit_mb} MB",
        )


@app.get("/healthz")
def healthz() -> dict:
    """Liveness for `km status` / systemd. No DB touch — liveness, not readiness."""
    return {"status": "ok"}


class _InvalidFilename(Exception):
    def __init__(self, raw: str | None) -> None:
        self.raw = raw


class _MultipartFileSink:
    """python_multipart push-parser callbacks: stream the FIRST part named
    `file` straight into `target` (the spool file on the raw filesystem, M33);
    every other part is ignored. The filename basename is validated BEFORE any
    part data is written (T14-DA-4: ''/'.'/'..' → `_InvalidFilename`)."""

    def __init__(self, target: Path) -> None:
        self._target = target
        self._out: BinaryIO | None = None
        self._field = bytearray()
        self._value = bytearray()
        self._headers: dict[bytes, bytes] = {}
        self._writing = False
        self.found = False
        self.filename: str | None = None
        self.basename = "upload.bin"

    def callbacks(self) -> MultipartCallbacks:
        return {
            "on_part_begin": self._on_part_begin,
            "on_header_field": self._on_header_field,
            "on_header_value": self._on_header_value,
            "on_header_end": self._on_header_end,
            "on_headers_finished": self._on_headers_finished,
            "on_part_data": self._on_part_data,
            "on_part_end": self._on_part_end,
        }

    def _on_part_begin(self) -> None:
        self._headers = {}

    def _on_header_field(self, data: bytes, start: int, end: int) -> None:
        self._field += data[start:end]

    def _on_header_value(self, data: bytes, start: int, end: int) -> None:
        self._value += data[start:end]

    def _on_header_end(self) -> None:
        self._headers[bytes(self._field).lower()] = bytes(self._value)
        self._field = bytearray()
        self._value = bytearray()

    def _on_headers_finished(self) -> None:
        if self.found:
            return
        _, params = parse_options_header(self._headers.get(b"content-disposition", b""))
        if params.get(b"name") != b"file":
            return
        raw = params.get(b"filename")
        self.filename = raw.decode("utf-8", "replace") if raw is not None else None
        basename = Path(self.filename or "upload.bin").name  # basename only — no traversal
        if not basename or basename in {".", ".."}:
            raise _InvalidFilename(self.filename)
        self.basename = basename
        self._out = self._target.open("wb")
        self._writing = True
        self.found = True

    def _on_part_data(self, data: bytes, start: int, end: int) -> None:
        if self._writing and self._out is not None:
            self._out.write(data[start:end])

    def _on_part_end(self) -> None:
        if self._writing:
            self.close()
            self._writing = False

    def close(self) -> None:
        if self._out is not None:
            self._out.close()
            self._out = None


@app.post(UPLOAD_PATH)
async def upload(
    request: Request,
    user: Annotated[UserCtx, Depends(require_admin)],
    _size_ok: Annotated[None, Depends(_upload_size_guard)],  # AFTER require_admin (T4-DA-1)
    source_type: str | None = None,
    priority: int = 5,
) -> dict:
    """FR-I1 upload path: stream-parse → spool (raw fs) → rename in →
    `ingest_path` (one transaction).

    OI-850 (session 141b, PUS T0.1): CORPUS upload is ADMIN-ONLY (`require_admin`, 401/403).
    The dependency resolves before the size guard and before the query parameters are
    validated, so a non-admin gets 403 before any body byte is read and before
    `source_type` (authority tier) or `priority` is honoured or even validated: no 422/413
    oracle, no document or raw object, no `meta.aka` append of the caller's filename on a
    sha dedup, and no `doc_id` in the reply (the dedup existence oracle). An admin keeps the
    pre-OI-850 behaviour unchanged. Personal uploads (PUS) get their own endpoints with a
    server-derived source_type; they never use this route.

    Deliberately does NOT take an `UploadFile` parameter: FastAPI resolves
    those by fully parsing the multipart body (spooled to the SYSTEM tempdir)
    before endpoint code runs, which defeats both the M33 raw-filesystem-spool
    contract and any in-handler size guard for chunked uploads (T14-DA-1)."""
    from km.ingest.intake import ingest_path

    if source_type is not None and source_type not in _SOURCE_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"unknown source_type {source_type!r}; valid: {sorted(_SOURCE_TYPES)}",
        )

    ctype, ct_params = parse_options_header(request.headers.get("content-type"))
    boundary = ct_params.get(b"boundary")
    if ctype != b"multipart/form-data" or not boundary:
        raise HTTPException(
            status_code=422, detail="expected multipart/form-data with a 'file' part"
        )

    cfg = load_config()
    limit_mb = upload_limit_mb(cfg.toml)
    limit_bytes = limit_mb * 1024 * 1024
    raw_dir = Path(cfg.paths["raw"])
    updir = raw_dir / ".upload" / uuid.uuid4().hex  # spool on the raw filesystem
    updir.mkdir(parents=True, exist_ok=True)
    part = updir / ".part"
    sink = _MultipartFileSink(part)
    parser = MultipartParser(boundary, callbacks=sink.callbacks())
    try:
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > limit_bytes:
                # Stop reading — bounds disk AND transfer. Same status + detail body as
                # `_upload_size_guard`'s declared-Content-Length rejection.
                raise HTTPException(
                    status_code=413,
                    detail=f"upload exceeds intake.upload_limit_mb = {limit_mb} MB",
                )
            if chunk:
                parser.write(chunk)
        parser.finalize()
        if not sink.found:
            raise HTTPException(status_code=422, detail="multipart body has no 'file' part")
        spooled = updir / sink.basename
        part.replace(spooled)  # rename in — the spool entry now carries the real name/ext

        engine = _engine_for(cfg)
        with engine.connect() as conn:
            eff = effective_config(conn, cfg.toml)
        doc_id = ingest_path(
            engine,
            spooled,
            source_type=source_type,
            priority=priority,
            # T5-DA-2: uploads are OUTSIDE the intake dir — the name feeds
            # mapping rules only, never the M8 version-identity namespace.
            classify_relpath=sink.basename,
            cfg=eff,
            raw_dir=raw_dir,
        )
        return {"doc_id": str(doc_id)}
    except _InvalidFilename as exc:
        raise HTTPException(status_code=422, detail=f"invalid upload filename {exc.raw!r}") from exc
    except FormParserError as exc:
        raise HTTPException(status_code=400, detail=f"malformed multipart body: {exc}") from exc
    finally:
        # Every exit path closes the sink and clears the spool entry; a partial
        # upload never leaves a file outside the spool dir (the raw store is
        # written atomically by ingest_path itself).
        sink.close()
        shutil.rmtree(updir, ignore_errors=True)
