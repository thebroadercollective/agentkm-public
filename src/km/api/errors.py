"""Fixed error bodies for personal-scope requests (PUS-P4-H4; docs/plans/session-142/pus/CONTRACTS.md C-C,
section 3.1: "Errors on a personal-scope route carry a fixed body. No database error text is returned").

A request is personal when it names scope ``mine`` or addresses the always-personal family ``/me/…``. For such a
request:

* an UNHANDLED exception is answered with ``500 {"detail": "internal error"}``;
* an ``HTTPException`` of status 500 or above keeps its status and loses its detail (a handler that builds a 5xx
  detail from an exception's text must not carry that text out).

4xx bodies are the routes' own fixed strings and the request's own ids; they are not rewritten.

Corpus requests are untouched: an unhandled error is still Starlette's plain ``Internal Server Error`` and an
``HTTPException`` is rendered by FastAPI's own handler.

The log line names the exception CLASS and the route TEMPLATE only. The exception's text is never logged here: a
driver error can quote a statement and its parameters, which on the personal plane is a user's content.
(Starlette re-raises an unhandled exception after the response is sent, so the server's own traceback still
appears in the journal; keeping parameters out of THAT text needs ``hide_parameters`` on the personal engine,
which is ``km.common.db``'s — reported as an open point of this lane.)
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from km.pus.scope import SCOPE_HEADER

__all__ = ["PERSONAL_ERROR_BODY", "install_personal_error_handlers", "is_personal_request"]

log = logging.getLogger(__name__)

#: The one body of a failed personal-scope request.
PERSONAL_ERROR_BODY: dict[str, str] = {"detail": "internal error"}
_PERSONAL_PREFIX = "/me/"


def is_personal_request(request: Request) -> bool:
    """True for a request that names scope ``mine`` or addresses ``/me/…`` — whether or not the scope was
    entered (a failure INSIDE the scope dependency is a personal failure too)."""
    return request.headers.get(SCOPE_HEADER) == "mine" or request.url.path.startswith(
        _PERSONAL_PREFIX
    )


def _route_template(request: Request) -> str:
    route = request.scope.get("route")
    return str(getattr(route, "path", "?"))


async def _unhandled(request: Request, exc: Exception) -> Response:
    if is_personal_request(request):
        log.error(
            "personal-scope request failed: %s %s (%s)",
            request.method,
            _route_template(request),
            type(exc).__name__,
        )
        return JSONResponse(status_code=500, content=PERSONAL_ERROR_BODY)
    return PlainTextResponse("Internal Server Error", status_code=500)


async def _http(request: Request, exc: Exception) -> Response:
    if not isinstance(exc, StarletteHTTPException):  # registered for that class only
        return await _unhandled(request, exc)
    if exc.status_code >= 500 and is_personal_request(request):
        log.error(
            "personal-scope request refused with %d: %s %s",
            exc.status_code,
            request.method,
            _route_template(request),
        )
        return JSONResponse(
            status_code=exc.status_code, content=PERSONAL_ERROR_BODY, headers=exc.headers
        )
    return await http_exception_handler(request, exc)


def install_personal_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(Exception, _unhandled)
    app.add_exception_handler(StarletteHTTPException, _http)
