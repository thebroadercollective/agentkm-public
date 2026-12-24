"""Admin answer-quality stats (session 138 lane L-B, B7 / OI-778; plan PLAN-UI-r1 §6 B7).

The owner ruled (OI-778) that draft failures, their reasons and regenerations are NOT shown to the user — every
completed answer is labelled "Verified answer" — and are instead stats the ADMIN reviews. This route reads them from
``km.answers.post_check`` (the pipeline's own record; nothing new is written):

* ``by_status`` — the terminal status of each answer, DERIVED by ``km.retrieval.citations.answer_status`` (the same
  precedence ``run_ask`` applies; there is no status column).
* ``reasons`` — answers per reason on the DELIVERED answer (``unresolved_citation``, ``uncited_sentence``,
  ``zero_assertion``, ``tension_appended``, ``page_only``, ``context_trim``, ``empty_selection``,
  ``synthesis_context_overflow``, ``regenerated``) and per reason the FIRST DRAFT failed on when it was regenerated
  (``draft_unresolved_citation``, ``draft_uncited_sentence``, ``draft_zero_assertion``, ``draft_page_only``,
  ``draft_tension_missing``, ``draft_dialect``) — counts only, never answer text.
* ``per_day`` — totals / flagged / replaced per UTC day, oldest first.

Bounded (recurring mistake 17): ``days`` 1..365, at most :data:`ANSWER_STATS_MAX_ROWS` rows read (the newest), under
a ``statement_timeout``; ``truncated`` says the window held more.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text

from km.api.auth import UserCtx
from km.api.deps import request_engine, require_admin
from km.retrieval.citations import answer_status

router = APIRouter(prefix="/admin", tags=["admin"])

ANSWER_STATS_MAX_ROWS = 50_000
ANSWER_STATS_TIMEOUT_MS = 10_000
STATUSES = ("confirmed", "replaced", "appended", "flagged")


def final_reasons(pc: dict[str, Any]) -> list[str]:
    """The reasons recorded on the DELIVERED answer's post_check."""
    out: list[str] = []
    if pc.get("empty_selection"):
        out.append("empty_selection")
    if pc.get("unresolved_refs"):
        out.append("unresolved_citation")
    if pc.get("uncited_sentences"):
        out.append("uncited_sentence")
    if pc.get("zero_assertion"):
        out.append("zero_assertion")
    if pc.get("tension_ok") is False:
        out.append("tension_appended")
    if pc.get("page_only"):
        out.append("page_only")
    if "context_trim" in pc:
        out.append("context_trim")
    if pc.get("synthesis_context_overflow"):
        out.append("synthesis_context_overflow")
    if pc.get("attempts") == 2:
        out.append("regenerated")
    return out


def draft_reasons(pc: dict[str, Any]) -> list[str]:
    """Why the FIRST draft was regenerated (``attempt_details[0]``, OI-212), or [] when it was not."""
    details = pc.get("attempt_details")
    if not isinstance(details, list) or not details or not isinstance(details[0], dict):
        return []
    d = details[0]
    if not d.get("regenerated"):
        return []
    out: list[str] = []
    if d.get("unresolved_refs"):
        out.append("draft_unresolved_citation")
    if d.get("uncited_sentences_total") or d.get("uncited_sentences"):
        out.append("draft_uncited_sentence")
    if d.get("zero_assertion"):
        out.append("draft_zero_assertion")
    if d.get("page_only"):
        out.append("draft_page_only")
    if d.get("tension_ok") is False:
        out.append("draft_tension_missing")
    if d.get("dialect_markers"):
        out.append("draft_dialect")
    return out


def summarize(rows: list[tuple[datetime, dict | None]], *, days: int, since: datetime) -> dict:
    """PURE: the stats payload over ``(created_at, post_check)`` rows."""
    by_status: Counter[str] = Counter({s: 0 for s in STATUSES})
    reasons: Counter[str] = Counter()
    per_day: dict[str, Counter[str]] = defaultdict(Counter)
    regenerated = 0
    for created_at, post_check in rows:
        pc = post_check if isinstance(post_check, dict) else {}
        status = answer_status(pc)
        by_status[status] += 1
        reasons.update(final_reasons(pc))
        reasons.update(draft_reasons(pc))
        if pc.get("attempts") == 2:
            regenerated += 1
        day = created_at.astimezone(UTC).date().isoformat()
        per_day[day]["total"] += 1
        per_day[day][status] += 1
    return {
        "days": days,
        "since": since.isoformat(),
        "total": len(rows),
        "by_status": {s: by_status[s] for s in STATUSES},
        "reasons": dict(sorted(reasons.items())),
        "regenerated": regenerated,
        "per_day": [
            {
                "day": day,
                "total": c["total"],
                "flagged": c["flagged"],
                "replaced": c["replaced"],
            }
            for day, c in sorted(per_day.items())
        ],
    }


@router.get("/answer-stats")
def answer_stats(
    user: Annotated[UserCtx, Depends(require_admin)],
    days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> dict:
    since = datetime.now(UTC) - timedelta(days=days)
    with (
        request_engine().begin() as conn
    ):  # begin(): SET LOCAL needs a transaction; nothing is written
        conn.execute(text(f"SET LOCAL statement_timeout = {int(ANSWER_STATS_TIMEOUT_MS)}"))
        rows = conn.execute(
            text(
                "SELECT created_at, post_check FROM km.answers"
                " WHERE created_at >= :since ORDER BY created_at DESC LIMIT :n"
            ),
            {"since": since, "n": ANSWER_STATS_MAX_ROWS + 1},
        ).all()
    truncated = len(rows) > ANSWER_STATS_MAX_ROWS
    out = summarize(
        [(r.created_at, r.post_check) for r in rows[:ANSWER_STATS_MAX_ROWS]], days=days, since=since
    )
    out["truncated"] = truncated
    return out
