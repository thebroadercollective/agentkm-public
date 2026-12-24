"""Production frontend serving (OI-221): SPA navigation middleware + asset files.

Owner-ratified shape (session 37): the built Vite app (``frontend/dist``) is served
by km-api itself — same origin as the API, so the frontend's relative ``fetch``
paths and the LAN-HTTP ``km_session`` cookie work unchanged, and no reverse proxy
sits in front of the ``/ask`` SSE stream (session-17 scar).

Routing rule (Fable review MUST-FIX 1): SPA client routes collide byte-identically
with API routes (``/pages/:id`` = ``GET /pages/{page_id}``, ``/admin``, ``/review``,
``/tensions``, ``/ask``), and FastAPI matches explicit routes before any catch-all —
so a path-prefix fallback would 401/JSON every deep link and browser refresh. The
correct discriminator is the one the dev proxy already uses (``vite.config.ts``
``bypass``): **a GET whose Accept includes ``text/html`` is a browser NAVIGATION**
and gets ``index.html``; fetch/XHR/SSE/image requests never carry ``text/html`` and
fall through to the router. This middleware runs BEFORE routing (pure ASGI), which
is the only position that beats explicit route matching.

The middleware also serves ``/assets/*`` directly (content-hashed filenames →
``Cache-Control: immutable``): one code path, no import-time StaticFiles mount that
would break when ``frontend/dist`` is absent. Missing dist → **503 on every
navigation** (fail-visible, not fail-dead: the API keeps serving JSON callers).

``API_PREFIXES`` is the verbatim twin of the list in ``frontend/vite.config.ts``
(pinned equal by ``tests/unit/api/test_spa_serving.py``); under the Accept rule it
is documentation of the shared contract rather than the routing discriminator.
"""

from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger(__name__)

#: Verbatim copy of frontend/vite.config.ts API_PREFIXES (test-pinned equal).
#: Known deltas vs the backend's real surface, carried from the vite comment:
#: /reports and /eval exist only under /admin/* (redundant, harmless); the backend
#: additionally serves /ingest/upload and /healthz (no browser navigation to either).
API_PREFIXES = (
    "/auth",
    # E7: `/api/health` + `/api/adjudication/disagreements` (design §1.1, §2) — the two E7
    # endpoints are named outside the `/admin` prefix, so `/api` is its own shared prefix.
    "/api",
    "/ask",
    "/traces",
    "/probe",
    "/admin",
    "/documents",
    "/chunks",
    "/derived",
    "/pages",
    "/entities",
    "/tensions",
    "/review",
    "/reports",
    "/eval",
    "/saved",
    "/answers",
    # Session 141 integration I5 (R-141-1, conversational Ask): GET/PATCH /conversations* + the Markdown export.
    "/conversations",
    # Session 142 lane pus-api (Personal User Stores, CONTRACTS C-C 3.1): the always-personal family `/me/store/*`
    # (uploads, the user's own list, the personal page image). Added to vite's list in the same merge.
    "/me",
)

#: Paths the navigation rule must never intercept even on a text/html GET:
#: /assets/* are the app's own files (served below), /healthz is the liveness
#: contract for `km status`/systemd. Matching is exact-or-prefix per entry
#: (diff-review A-1: "/healthz" must not exempt "/healthzfoo").
#:
#: HEAD is deliberately NOT a navigation (diff-review A-2): `HEAD /` returns
#: 404/405 from the router, and FastAPI APIRoutes do not auto-answer HEAD at all —
#: uptime checks must use GET /healthz (HEAD-based checks are unsupported).
_EXEMPT_EXACT = ("/healthz",)
_EXEMPT_PREFIXES = ("/assets/",)

#: Repo-rooted default; tests monkeypatch this module attribute.
DIST_DIR = Path(__file__).resolve().parents[3] / "frontend" / "dist"


def _header(scope: dict, name: bytes) -> str:
    for k, v in scope.get("headers", []):
        if k == name:
            return v.decode("latin-1")
    return ""


async def _send_bytes(send, status: int, body: bytes, content_type: str, cache: str) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", content_type.encode()),
                (b"content-length", str(len(body)).encode()),
                (b"cache-control", cache.encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class SPAMiddleware:
    """Pure-ASGI pre-routing middleware: navigations → index.html; /assets → files."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope["method"] != "GET":
            await self.app(scope, receive, send)
            return
        path: str = scope["path"]

        if path.startswith("/assets/"):
            await self._serve_asset(path, send)
            return

        accept = _header(scope, b"accept")
        is_navigation = (
            "text/html" in accept
            and path not in _EXEMPT_EXACT
            and not any(path.startswith(p) for p in _EXEMPT_PREFIXES)
        )
        if is_navigation:
            index = DIST_DIR / "index.html"
            if not index.is_file():
                await _send_bytes(
                    send,
                    503,
                    b"frontend not built: frontend/dist/index.html missing "
                    b"(run `npm run build` in frontend/)",
                    "text/plain; charset=utf-8",
                    "no-store",
                )
                return
            await _send_bytes(send, 200, index.read_bytes(), "text/html; charset=utf-8", "no-store")
            return

        await self.app(scope, receive, send)

    async def _serve_asset(self, path: str, send) -> None:
        assets_root = (DIST_DIR / "assets").resolve()
        target = (DIST_DIR / path.lstrip("/")).resolve()
        # Traversal guard: the resolved target must stay inside dist/assets.
        if not target.is_relative_to(assets_root) or not target.is_file():
            await _send_bytes(send, 404, b"not found", "text/plain; charset=utf-8", "no-store")
            return
        ctype = _CONTENT_TYPES.get(target.suffix, "application/octet-stream")
        # Vite content-hashes every filename under assets/ → safe to cache forever.
        await _send_bytes(
            send, 200, target.read_bytes(), ctype, "public, max-age=31536000, immutable"
        )


_CONTENT_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".woff2": "font/woff2",
    ".map": "application/json",
    ".ico": "image/x-icon",
}


def boot_check() -> None:
    """Log the serving posture once at startup (fail-visible, never fail-dead)."""
    if (DIST_DIR / "index.html").is_file():
        log.info("OI-221 frontend serving: %s", DIST_DIR)
    else:
        log.warning(
            "OI-221 frontend NOT BUILT (%s missing) — API-only; navigations get 503",
            DIST_DIR / "index.html",
        )
