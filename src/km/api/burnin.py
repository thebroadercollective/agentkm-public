"""Burn-in promotion API (Wave 6a Task B3; addendum #7, FR-E3, `[admin]`).

* ``GET  /admin/burnin`` — ``{precision, sample_size, window, threshold, promotable,
  candidates:[{tension_id, ttype, impact}]}``. ``precision``/``promotable`` come from
  ``reports.precision.measure_burnin`` (the SAME formula the weekly report calls);
  ``candidates`` are the user-invisible hard tensions the offer would promote (impact DESC).
* ``POST /admin/burnin/promote`` ``{note?}`` — if (and only if) ``promotable``, flip every
  eligible user-invisible hard tension to ``visibility='user'`` in ONE txn, each audited
  ``basis='burnin_promote'``; **409** when not promotable.

This is an OFFER: no stage/scheduler ever sets ``visibility`` — only this explicit admin
call (invariant 3). Every route requires ``role='admin'`` (Global constraint 11). The
aggregate ``burnin_promote`` basis is distinct from Wave-5's per-tension
``manual_promote_pre_burnin`` (D-IMPL-57).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text

from km.api.auth import UserCtx
from km.api.deps import audit, request_engine, require_admin
from km.common.config import effective_config, load_config
from km.reports.precision import (
    CANDIDATE_IDS_SQL,
    CANDIDATES_LIMIT,
    ELIGIBLE_WHERE,
    measure_burnin,
    promotable_candidates,
)

router = APIRouter(prefix="/admin", tags=["burnin"])

# The audit basis for the automatic aggregate burn-in promote (distinct from the Wave-5
# per-tension manual_promote_pre_burnin basis; D-IMPL-57).
_BURNIN_PROMOTE_BASIS = "burnin_promote"


class PromoteBody(BaseModel):
    note: str | None = None


@router.get("/burnin")
def burnin_status(user: Annotated[UserCtx, Depends(require_admin)]) -> dict:
    """Current burn-in measurement + the candidate set the offer would promote.

    ``truncated`` (OI-35 / silent-degradation-discoverability): true the moment the
    ``candidates`` list hit ``CANDIDATES_LIMIT`` and was capped — never silently hidden.
    """
    toml = load_config().toml
    with request_engine().connect() as conn:
        eff = effective_config(conn, toml)
        measurement = measure_burnin(conn, eff)
        # Explicit cap (not the imported default): this is the SAME module-level
        # CANDIDATES_LIMIT the promote UPDATE below binds, so a test (or a future config knob)
        # that overrides `km.api.burnin.CANDIDATES_LIMIT` changes the candidate list and the
        # promote set identically — they can never drift apart.
        candidates, truncated = promotable_candidates(conn, cap=CANDIDATES_LIMIT)
    return {**measurement.as_dict(), "candidates": candidates, "truncated": truncated}


@router.post("/burnin/promote")
def burnin_promote(
    user: Annotated[UserCtx, Depends(require_admin)],
    body: PromoteBody | None = None,
) -> dict:
    """Accept the burn-in offer: promote the eligible hard tensions, or 409 if not promotable."""
    toml = load_config().toml
    note = None if body is None else body.note
    with request_engine().begin() as conn:
        eff = effective_config(conn, toml)
        measurement = measure_burnin(conn, eff)
        if not measurement.promotable:
            # Nothing is written — the begin() context rolls back on this raise.
            raise HTTPException(
                status_code=409,
                detail=(
                    "burn-in not promotable: sample"
                    f" {measurement.sample_size} / precision {measurement.precision}"
                    f" below the {measurement.threshold} bar"
                ),
            )
        # OI-35 / Global constraint 8: bound the UPDATE to EXACTLY the same set
        # `promotable_candidates()` would display — never the full unbounded ELIGIBLE_WHERE
        # set. `CANDIDATE_IDS_SQL` shares its predicate + ORDER BY + LIMIT with the display
        # query (precision.py), so an admin can never promote a tension they weren't shown
        # as a candidate (invariant 3: humans adjudicate what they saw).
        promoted = list(
            conn.execute(
                text(
                    "UPDATE km.tensions SET visibility = 'user', updated_at = now()"
                    f" WHERE tension_id IN ({CANDIDATE_IDS_SQL})"
                    # K3 lane L5: re-read under the row lock: the machine may have settled the row since the list was read
                    f" AND {ELIGIBLE_WHERE}"
                    " RETURNING tension_id"
                ),
                {"cap": CANDIDATES_LIMIT},
            ).scalars()
        )
        for tid in promoted:
            audit(
                conn,
                actor=user.user_id,
                action="tension.promote_visibility",
                ref={
                    "tension_id": str(tid),
                    "basis": _BURNIN_PROMOTE_BASIS,
                    "note": note,
                },
            )
    return {
        "promoted": [str(t) for t in promoted],
        "count": len(promoted),
        "precision": measurement.precision,
        "sample_size": measurement.sample_size,
    }
