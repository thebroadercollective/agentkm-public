"""The kmeval HTTP API (API-CONTRACT.md v1): every route under ``/api`` behind the admin session cookie,
``/healthz`` open, and the built SPA (``KMEVAL_UI_DIST``) served at ``/`` with an index.html fallback.

Config comes from the environment at :func:`create_app` time (``KMEVAL_DB``, ``KMEVAL_PACKS``,
``KMEVAL_KEYS``,
``KMEVAL_ADMIN_PASSWORD_HASH`` (bcrypt), ``KMEVAL_SESSION_SECRET``, ``KMEVAL_UI_DIST``). A missing setting
never breaks import: the routes that need it answer 503.

Request-validation errors are answered WITHOUT the offending input (FastAPI's default 422 body echoes it,
which would echo an ``api_key``).
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse

from kmeval.api.auth import SessionSigner
from kmeval.api.deps import (
    AppState,
    PackStore,
    PreflightFn,
    ScorerFactory,
    Settings,
    default_preflight,
    default_scorer_factory,
)
from kmeval.api.routes_misc import public as misc_public
from kmeval.api.routes_misc import router as misc_router
from kmeval.api.routes_results import router as results_router
from kmeval.api.routes_runs import router as runs_router


def _mount_spa(app: FastAPI, dist: Path) -> None:
    root = dist.resolve()
    index = root / "index.html"

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:  # pyright: ignore[reportUnusedFunction]
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "not found")
        if path:
            cand = (root / path).resolve()
            if cand.is_relative_to(root) and cand.is_file():
                return FileResponse(cand)
        if not index.is_file():
            raise HTTPException(404, "UI not built")
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


def create_app(
    settings: Settings | None = None,
    *,
    scorer_factory: ScorerFactory | None = None,
    preflight_fn: PreflightFn | None = None,
) -> FastAPI:
    s = settings if settings is not None else Settings.from_env()
    app = FastAPI(title="kmeval", docs_url=None, redoc_url=None)
    app.state.kmeval = AppState(
        settings=s,
        signer=SessionSigner(s.session_secret),
        packs=PackStore(s.packs_dir),
        scorer_factory=scorer_factory or default_scorer_factory,
        preflight_fn=preflight_fn or default_preflight,
    )

    @app.exception_handler(RequestValidationError)
    async def _validation(  # pyright: ignore[reportUnusedFunction]
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        del request
        detail = [
            {"loc": list(e.get("loc", ())), "msg": str(e.get("msg", "")), "type": str(e.get("type", ""))}
            for e in exc.errors()
        ]
        return JSONResponse({"detail": detail}, status_code=422)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"status": "ok"}

    app.include_router(misc_public)
    app.include_router(misc_router)
    app.include_router(runs_router)
    app.include_router(results_router)

    @app.api_route(
        "/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False
    )
    def api_unknown(path: str) -> None:  # pyright: ignore[reportUnusedFunction]
        raise HTTPException(404, f"no route /api/{path}")

    if s.ui_dist is not None:
        _mount_spa(app, s.ui_dist)
    return app


app = create_app()
