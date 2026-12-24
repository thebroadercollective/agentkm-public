"""Admin API for the OI-29 silent-degradation surface (design §6.2).

TWO READ-ONLY ROUTES, both admin-only and both audited by the existing middleware:

* ``GET /admin/degradations`` — the whole catalog, rendered: every registered class with its
  tier, posture, last-fired and the prose that says where the degradation is actually
  persisted.
* ``GET /admin/degradations/{class_id}`` — one class, with its recent ledger rows (event-shaped)
  or its probe's state breakdown (state-shaped).

THREE PROPERTIES THAT ARE NOT NEGOTIABLE, because each one is a way this surface could lie:

1. **The payload is built by** :mod:`km.common.degradations.report`, the same builder behind
   ``km degradations --json``. ``km status`` renders the same catalog through the same probes.
   A class added once appears in all of them; none of them can drift into disagreeing about
   what is degrading (design §6.1/§6.2).
2. **Nothing is omitted.** A class with no probe is returned as ``posture: "unsurfaced"``; a
   class whose probe FAILED is returned as ``probe_ok: false`` with posture ``warn``. Omitting
   either would let the UI render a clean page for a system it could not measure — which is the
   silent degradation this whole epic is about, reproduced inside the tool built to find it.
3. **Read-only.** No route here writes, and none of them takes a mutation. The one write in the
   session-B surface is the boot check (``km.common.degradations.boot``), which runs once at
   API startup, not per request.

The routes are deliberately NOT cached and NOT polled aggressively by the frontend: the probes
are bounded (design §3.4) but they are still a dozen queries, and an ops panel on a 2-second
timer is how a status surface becomes the load it was meant to observe.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from km.api.auth import UserCtx
from km.api.deps import request_engine, require_admin
from km.common.degradations import report

router = APIRouter(prefix="/admin/degradations")

#: Window bounds. The floor stops a caller asking for a zero-hour window (every count would be
#: 0 and the page would look healthy); the ceiling stops an unbounded scan of the ledger.
MIN_WINDOW_HOURS = 1
MAX_WINDOW_HOURS = 24 * 90


@router.get("")
def degradations_catalog(
    user: Annotated[UserCtx, Depends(require_admin)],
    hours: Annotated[int, Query(ge=MIN_WINDOW_HOURS, le=MAX_WINDOW_HOURS)] = (
        report.DEFAULT_WINDOW_HOURS
    ),
) -> dict:
    """The rendered catalog for the last ``hours``."""
    with request_engine().connect() as conn:
        return report.build_report(conn, hours)


@router.get("/{class_id}")
def degradation_class(
    class_id: str,
    user: Annotated[UserCtx, Depends(require_admin)],
    hours: Annotated[int, Query(ge=MIN_WINDOW_HOURS, le=MAX_WINDOW_HOURS)] = (
        report.DEFAULT_WINDOW_HOURS
    ),
    limit: Annotated[int, Query(ge=1, le=report.MAX_DETAIL_ROWS)] = 50,
) -> dict:
    """One class, with its recent ledger rows or its state breakdown.

    404 rather than an empty body for an unknown id: the vocabulary is CLOSED (design §3.3), so
    an unknown class is a caller error, not an empty result set — returning an empty page would
    make a typo look like a healthy class.
    """
    with request_engine().connect() as conn:
        try:
            return report.class_detail(conn, class_id, hours=hours, limit=limit)
        except KeyError:
            raise HTTPException(
                status_code=404, detail=f"unknown degradation class {class_id!r}"
            ) from None
