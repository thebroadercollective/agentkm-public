"""Weekly report API (Wave 6a Task B3; FR-A3, M21, `[admin]`).

* ``GET  /admin/reports/weekly``              — index (metadata, newest first; no payload).
* ``GET  /admin/reports/weekly/{report_id}``  — one report's full payload.
* ``POST /admin/reports/weekly/generate``     — manual trigger: writes a versioned
  ``km.reports`` row (``report_type='weekly'``) + an audit row in ONE txn. The systemd
  ``.timer`` is Wave 7; ``km report weekly`` is the CLI trigger.

Every route requires ``role='admin'`` (Global constraint 11). Reads use ``.connect()``; the
generate write reuses the ``deps.audit`` one-txn pattern (invariant 6).
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import text

from km.api.auth import UserCtx
from km.api.deps import audit, request_engine, require_admin
from km.common.config import effective_config, load_config
from km.reports.weekly import write_weekly_report

router = APIRouter(prefix="/admin", tags=["weekly"])

_META_COLS = (
    "report_id, report_type, period_start, period_end, generator_version, generated_by, created_at"
)


class GenerateBody(BaseModel):
    """Optional operator note recorded on the generate audit row."""

    note: str | None = None


def _meta(row) -> dict:
    return {
        "report_id": str(row["report_id"]),
        "report_type": row["report_type"],
        "period_start": row["period_start"].isoformat() if row["period_start"] else None,
        "period_end": row["period_end"].isoformat() if row["period_end"] else None,
        "generator_version": row["generator_version"],
        "generated_by": row["generated_by"],
        "created_at": row["created_at"].isoformat(),
    }


@router.get("/reports/weekly")
def list_weekly(
    user: Annotated[UserCtx, Depends(require_admin)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict:
    """Newest-first index of weekly reports (metadata only — payload via the detail route)."""
    with request_engine().connect() as conn:
        rows = (
            conn.execute(
                text(
                    f"SELECT {_META_COLS} FROM km.reports"
                    " WHERE report_type = 'weekly'"
                    " ORDER BY created_at DESC LIMIT :lim"
                ),
                {"lim": limit},
            )
            .mappings()
            .all()
        )
    return {"reports": [_meta(r) for r in rows]}


@router.get("/reports/weekly/{report_id}")
def get_weekly(
    report_id: uuid.UUID,
    user: Annotated[UserCtx, Depends(require_admin)],
) -> dict:
    """One weekly report with its full FR-A3 ``payload``."""
    with request_engine().connect() as conn:
        row = (
            conn.execute(
                text(
                    f"SELECT {_META_COLS}, payload FROM km.reports"
                    " WHERE report_id = :id AND report_type = 'weekly'"
                ),
                {"id": report_id},
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        raise HTTPException(status_code=404, detail=f"unknown weekly report {report_id}")
    return {**_meta(row), "payload": row["payload"]}


@router.post("/reports/weekly/generate")
def generate_weekly(
    user: Annotated[UserCtx, Depends(require_admin)],
    body: GenerateBody | None = None,
) -> dict:
    """Manual trigger — write one versioned ``km.reports`` row + audit, in ONE txn."""
    toml = load_config().toml
    with request_engine().begin() as conn:
        eff = effective_config(conn, toml)
        result = write_weekly_report(conn, eff, generated_by=user.user_id)
        audit(
            conn,
            actor=user.user_id,
            action="report.weekly.generate",
            ref={
                "report_id": result["report_id"],
                "generator_version": result["generator_version"],
                "note": None if body is None else body.note,
            },
        )
    return result
