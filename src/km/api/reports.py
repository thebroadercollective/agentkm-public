"""Ingest trends + eval dashboard API (Wave 6a Task B2; read-only, ``[admin]``).

Task B1 pre-mounts this router (``app.py`` mount-ownership rule); B2 fills the routes.
Everything here is a **read** over already-persisted artefacts (Global constraint 2): the
handlers open ``corpus_engine().connect()`` and never ``.begin()`` — a report read must not
hold a write transaction. Reads are bounded (Global constraint 8): the trends window is
clamped and every roll-up carries a ``LIMIT``; the eval index reads a bounded number of files
(the newest ``MAX_EVAL_RUNS`` by mtime, chosen before any file is opened).

* ``GET /admin/ingest/trends?weeks=`` — server-aggregated ingest roll-ups the frontend just
  renders: current per-``(source_type, language, stage, metric)`` gate state from
  ``km.strata_gates`` (a CURRENT-STATE table — NOT windowed, so a long-stale failing stratum
  stays visible), weekly docs-processed buckets from ``km.documents`` inside the clamped
  ``weeks`` window, and current queue depths from ``km.jobs`` + ``km.review_items``.
* ``GET /admin/eval/runs`` — index of the scored ``EvalReport`` JSON files under the configured
  ``eval.report_dir`` (``km-eval`` writes ``<run_id>.json`` there; see ``km.evalx.cli._out_dir``).
* ``GET /admin/eval/runs/{run_id}`` — one scored report verbatim, INCLUDING each suite's
  ``gold_manifest.content_hash`` (M28). Path-traversal-safe: a strict ``run_id`` regex plus
  resolved-path containment inside the report dir (mirrors ``ask.py``'s page-image guard);
  traversal / malformed / unknown id all 404.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text

from km.api.auth import UserCtx
from km.api.deps import corpus_engine, require_admin
from km.common.config import REPO_ROOT, Config

router = APIRouter(prefix="/admin", tags=["reports"])

# --- bounded-read knobs (Global constraint 8) ------------------------------
DEFAULT_WEEKS = 12
MAX_WEEKS = 104  # ~2 years; a hard clamp so `weeks=` can never demand an unbounded scan
ROLLUP_ROW_LIMIT = 2000  # per roll-up section
MAX_EVAL_RUNS = 500  # bounds BOTH the files read and the rows returned, however large the dir grows

#: A run_id keys one ``<run_id>.json`` scored report. Strict allowlist: no dot (blocks
#: ``.`` / ``..`` / ``x.json``), no slash, no ``%`` — so ``../etc/passwd``, ``..%2f…`` and
#: absolute paths never match. UUID4 hex + hyphen/underscore ids pass.
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


# ------------------------------------------------------------ config helpers
def _load_config() -> Config:
    # Resolved through km.api.app at call time so test monkeypatches of load_config apply
    # (same seam as km.api.deps.corpus_engine / ask.py._load_config).
    from km.api import app as app_module

    return app_module.load_config()


def _report_dir() -> Path:
    """The scored-report directory (``eval.report_dir``), mirroring ``km.evalx.cli._out_dir``:
    an absolute config value is used as-is; a relative one resolves under the repo root."""
    configured = _load_config().toml.get("eval", {}).get("report_dir", "eval/reports")
    p = Path(configured)
    return p if p.is_absolute() else REPO_ROOT / p


# ------------------------------------------------------- /admin/ingest/trends
_GATES_SQL = text(
    # strata_gates is an upsert-only CURRENT-STATE table (one row per stratum), NOT a time
    # series — so it is NOT windowed by :since. Windowing it would hide a stratum that flipped
    # to failing/advisory long ago and hasn't been re-evaluated (silent-degradation gap; the
    # gates rollup must surface the current state of ALL strata). The table is tiny + LIMIT-cap.
    #
    # `marginal` and `trust` ride along (OI-182 / OI-192, D-IMPL-240 A3/A4). Without them the
    # admin UI renders a green gate that the claim plane treats as degraded, and renders every
    # synthetic-transfer reading as if it were evidence — the exact visible-in-one-surface /
    # invisible-in-another failure the degradations catalog exists to prevent (OI-29).
    "SELECT source_type::text AS source_type, language, stage, metric,"
    "       measured, threshold, passing, marginal, trust, eval_run_id, updated_at"
    "  FROM km.strata_gates"
    " ORDER BY source_type, language, stage, metric"
    " LIMIT :lim"
)

# docs_processed IS a genuine weekly time series. Order by week DESC (+ tie-break cols) BEFORE
# the LIMIT so truncation drops the OLDEST weeks (keeping the most-recent window), then re-sort
# ascending in an outer query for rendering. Ordering DESC after the cap would silently drop the
# newest weeks and end a trends view months in the past.
_DOCS_SQL = text(
    "SELECT week, source_type, language, count FROM ("
    "  SELECT date_trunc('week', ingested_at)::date AS week,"
    "         source_type::text AS source_type, language, count(*) AS count"
    "    FROM km.documents"
    "   WHERE ingested_at >= :since"
    "   GROUP BY 1, 2, 3"
    "   ORDER BY 1 DESC, 2 DESC, 3 DESC"
    "   LIMIT :lim"
    ") sub"
    " ORDER BY week, source_type, language"
)

_JOBS_SQL = text(
    "SELECT stage, status, count(*) AS count  FROM km.jobs GROUP BY 1, 2 ORDER BY 1, 2 LIMIT :lim"
)

_REVIEW_SQL = text(
    "SELECT kind::text AS kind, status, count(*) AS count"
    "  FROM km.review_items"
    " GROUP BY 1, 2 ORDER BY 1, 2 LIMIT :lim"
)


@router.get("/ingest/trends")
def ingest_trends(
    user: Annotated[UserCtx, Depends(require_admin)],
    weeks: Annotated[int, Query()] = DEFAULT_WEEKS,
) -> dict[str, Any]:
    """Server-aggregated ingest roll-ups over a clamped ``weeks`` window.

    ``strata_gates`` is an upsert-only CURRENT-STATE table (one row per ``(source_type,
    language, stage, metric)``), so the ``gates`` section is the current gate state for ALL
    strata — deliberately NOT windowed by ``weeks`` (a stratum that flipped to failing/advisory
    long ago and hasn't been re-evaluated must still surface). Docs-processed IS a weekly series
    and honours the window; queue depths are a live snapshot. The frontend renders these rows.

    ``truncated`` (OI-35 / silent-degradation-discoverability): each roll-up section that can
    reach ``ROLLUP_ROW_LIMIT`` reports whether IT was capped — e.g. ``docs_processed`` at 2-yr
    retention (~11 source_types x ~4 languages x 104 weeks =~ 4576 rows) genuinely can exceed
    2000. Detected via the standard cap+1 peek (one extra row fetched, no second COUNT query).
    """
    weeks = max(1, min(int(weeks), MAX_WEEKS))
    since = datetime.now(UTC) - timedelta(weeks=weeks)
    peek = {"lim": ROLLUP_ROW_LIMIT + 1}
    with corpus_engine().connect() as conn:  # read: connect(), never begin()
        gates = conn.execute(_GATES_SQL, peek).mappings().all()  # current state, ALL strata
        docs = conn.execute(_DOCS_SQL, {"since": since, **peek}).mappings().all()
        jobs = conn.execute(_JOBS_SQL, peek).mappings().all()
        review = conn.execute(_REVIEW_SQL, peek).mappings().all()

    gates_truncated = len(gates) > ROLLUP_ROW_LIMIT
    gates = gates[:ROLLUP_ROW_LIMIT]

    docs_truncated = len(docs) > ROLLUP_ROW_LIMIT
    if docs_truncated:
        # _DOCS_SQL's inner query orders week DESC (+ tie-breaks) BEFORE its own LIMIT so
        # truncation there drops the OLDEST weeks — then the outer query re-sorts ASCENDING
        # for rendering. With the peek (+1), the one extra (oldest-in-window) row sorts to
        # the FRONT of that ascending result, not the back — drop index 0, not the tail.
        docs = docs[1:]

    jobs_truncated = len(jobs) > ROLLUP_ROW_LIMIT
    jobs = jobs[:ROLLUP_ROW_LIMIT]

    review_truncated = len(review) > ROLLUP_ROW_LIMIT
    review = review[:ROLLUP_ROW_LIMIT]

    return {
        "weeks": weeks,
        "window_start": since.isoformat(),
        "gates": [
            {
                "source_type": g["source_type"],
                "language": g["language"],
                "stage": g["stage"],
                "metric": g["metric"],
                "measured": g["measured"],
                "threshold": g["threshold"],
                "passing": g["passing"],
                "eval_run_id": g["eval_run_id"],
                "updated_at": g["updated_at"].isoformat() if g["updated_at"] else None,
            }
            for g in gates
        ],
        "docs_processed": [
            {
                "week": d["week"].isoformat(),
                "source_type": d["source_type"],
                "language": d["language"],
                "count": d["count"],
            }
            for d in docs
        ],
        "queue_depth": {
            "jobs": [dict(r) for r in jobs],
            "review_items": [dict(r) for r in review],
        },
        "truncated": {
            "gates": gates_truncated,
            "docs_processed": docs_truncated,
            "jobs": jobs_truncated,
            "review_items": review_truncated,
        },
    }


# --------------------------------------------------------- /admin/eval/runs
@router.get("/eval/runs")
def list_eval_runs(user: Annotated[UserCtx, Depends(require_admin)]) -> list[dict[str, Any]]:
    """Index the scored ``EvalReport`` JSON files under ``eval.report_dir`` (newest first,
    bounded). ``run_id`` is the file stem so ``GET /eval/runs/{run_id}`` always resolves."""
    root = _report_dir()
    out: list[dict[str, Any]] = []
    if root.is_dir():
        # Bound the WORK, not just the output (Global constraint 8): pick the newest
        # MAX_EVAL_RUNS files by mtime BEFORE any read, so IO/page-cache pressure scales with
        # the cap, never the total file count. Only these files get read + json-parsed below.
        newest = sorted(root.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[
            :MAX_EVAL_RUNS
        ]
        for path in newest:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # skip a truncated / non-JSON file rather than 500 the index
            if not isinstance(data, dict):
                continue
            out.append(
                {
                    "run_id": path.stem,
                    "created_at": data.get("created_at"),
                    "harness_version": data.get("harness_version"),
                    "suites": [
                        s.get("suite") for s in data.get("suites", []) if isinstance(s, dict)
                    ],
                    "config_hash": data.get("config_hash"),
                }
            )
    # Newest first; ISO-8601 timestamps sort lexicographically. Then hard-cap the index.
    out.sort(key=lambda r: r["created_at"] or "", reverse=True)
    return out[:MAX_EVAL_RUNS]


@router.get("/eval/runs/{run_id}")
def get_eval_run(run_id: str, user: Annotated[UserCtx, Depends(require_admin)]) -> dict[str, Any]:
    """One scored ``EvalReport`` JSON verbatim (incl. each suite's ``gold_manifest.content_hash``).

    Path-traversal guard (mirrors ``ask.py``'s page-image route): the strict ``run_id`` regex
    runs BEFORE any filesystem access, then the resolved candidate path must stay inside the
    report dir — a symlink escaping the sanctioned root resolves outside it and 404s.
    """
    if not _RUN_ID_RE.fullmatch(run_id):
        raise HTTPException(status_code=404, detail="eval run not found")
    root = _report_dir().resolve()
    candidate = (root / f"{run_id}.json").resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        raise HTTPException(status_code=404, detail="eval run not found")
    try:
        return json.loads(candidate.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="eval run not found") from exc
