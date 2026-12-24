"""Results, item list and item detail routes (API-CONTRACT "Results")."""

from __future__ import annotations

import json
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from kmeval.api.deps import AppState, get_conn, require_auth, state
from kmeval.api.routes_runs import merge_deviations, run_deviations_for, run_row
from kmeval.packs import AdjudicationItem, Pack
from kmeval.registry import LANGUAGES
from kmeval.scoring import resolve_scoring, scoring_header, scoring_suites, suite_results

router = APIRouter(prefix="/api", dependencies=[Depends(require_auth)])
Conn = Annotated[sqlite3.Connection, Depends(get_conn)]
PAGE_SIZE = 25  # v1.1 C5 default
PAGE_SIZE_MAX = 200


def _loads(s: str | None, default: Any) -> Any:
    return json.loads(s) if s else default


def _scoring(conn: sqlite3.Connection, run_id: str, scoring: str) -> str:
    try:
        return resolve_scoring(conn, run_id, scoring)
    except KeyError as e:
        raise HTTPException(404, str(e.args[0]) if e.args else "no such scoring") from e


def trust_of(suite: str, pack: Pack | None) -> dict[str, str]:
    """Per-language gold trust, read from the PACK (review finding 15): the MANIFEST's ``trust`` map when
    the pack
    declares one; else adjudication reads each scored pair's ``PairRec.trust`` and extract/generate items of
    the
    ``synthetic`` topic are ``synthetic`` while authored gold (model-authored + Fable-reconciled) is
    ``silver``
    (one tier -> that tier, several -> ``mixed``). Languages with no items are omitted."""
    if pack is None:
        return {}
    out: dict[str, str] = {}
    for lang in LANGUAGES:
        if lang in pack.manifest.trust:
            out[lang] = pack.manifest.trust[lang]
            continue
        items = [it for it in pack.items if it.language == lang]
        if not items:
            continue
        if isinstance(items[0], AdjudicationItem):
            tiers = {
                p.trust
                for it in items
                if isinstance(it, AdjudicationItem) and not it.canary
                for p in it.pairs
            }
        else:
            tiers = {"synthetic" if getattr(it, "topic", None) == "synthetic" else "silver" for it in items}
        if not tiers:
            continue
        out[lang] = tiers.pop() if len(tiers) == 1 else "mixed"
    return out


def _pack_for(st: AppState, pack_ids: dict[str, str], suite: str) -> Pack | None:
    pid = pack_ids.get(suite)
    return st.packs.load(pid) if pid else None


@router.get("/runs/{run_id}/results")
def results(
    run_id: str, conn: Conn, request: Request, scoring: Annotated[str, Query()] = "current"
) -> dict[str, Any]:
    st = state(request)
    r = run_row(conn, run_id)
    sid = _scoring(conn, run_id, scoring)
    pack_ids = _loads(r["pack_ids"], {})
    run_devs = _loads(r["deviations"], [])
    header = scoring_header(conn, sid)
    localities: list[str] = []
    suites: dict[str, Any] = {}
    for suite in scoring_suites(conn, sid):
        pack = _pack_for(st, pack_ids, suite)
        if pack is not None and pack.manifest.judge is not None:
            if pack.manifest.judge.locality not in localities:
                localities.append(pack.manifest.judge.locality)
        block = suite_results(conn, sid, suite)
        block["trust"] = trust_of(suite, pack)
        pack_devs = [d.model_dump(mode="json") for d in pack.manifest.deviations] if pack else []
        block["deviations"] = merge_deviations(pack_devs, run_deviations_for(run_devs, suite))
        suites[suite] = block
    return {
        "scoring": {
            "id": header["id"],
            "judge_id": header["judge_id"],
            "judge_locality": "; ".join(localities) if localities else None,
            "scorer_version": header["scorer_version"],
            "judge_canary": header["judge_canary"],
            "judge_drift": header["judge_drift"],
        },
        "suites": suites,
    }


def _unit_issues(conn: sqlite3.Connection, sid: str, suite: str) -> dict[str, list[str]]:
    """unit_id -> issue ids, from each issue's recorded example units (the engine keeps up to 20)."""
    out: dict[str, list[str]] = {}
    for row in conn.execute(
        "SELECT issue_id, examples FROM issues WHERE scoring_id = ? AND suite = ? ORDER BY issue_id",
        (sid, suite),
    ):
        for u in json.loads(row["examples"]):
            out.setdefault(u, []).append(row["issue_id"])
    return out


@router.get("/runs/{run_id}/items")
def items(
    run_id: str,
    conn: Conn,
    suite: Annotated[str, Query(min_length=1)],
    language: Annotated[str | None, Query()] = None,
    topic: Annotated[str | None, Query()] = None,
    family: Annotated[str | None, Query()] = None,
    issue: Annotated[str | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = PAGE_SIZE,
    scoring: Annotated[str, Query()] = "current",
) -> dict[str, Any]:
    run_row(conn, run_id)
    sid = _scoring(conn, run_id, scoring)
    sql = "SELECT * FROM item_results WHERE scoring_id = ? AND suite = ?"
    args: list[Any] = [sid, suite]
    for col, val in (("language", language), ("topic", topic), ("family", family)):
        if val:
            sql += f" AND {col} = ?"
            args.append(val)
    sql += " ORDER BY unit_id"
    by_unit = _unit_issues(conn, sid, suite)
    rows = [
        {
            "unit_id": x["unit_id"],
            "item_id": x["item_id"],
            "language": x["language"],
            "topic": x["topic"],
            "family": x["family"],
            "score": x["score"],
            "issues": by_unit.get(x["unit_id"], []),
        }
        for x in conn.execute(sql, args).fetchall()
    ]
    if issue:
        rows = [x for x in rows if issue in x["issues"]]
    lo = (page - 1) * page_size
    return {"items": rows[lo : lo + page_size], "total": len(rows), "page": page, "page_size": page_size}


@router.get("/runs/{run_id}/items/{suite}/{unit_id}")
def item_detail(
    run_id: str,
    suite: str,
    unit_id: str,
    conn: Conn,
    request: Request,
    scoring: Annotated[str, Query()] = "current",
) -> dict[str, Any]:
    r = run_row(conn, run_id)
    sid = _scoring(conn, run_id, scoring)
    ir = conn.execute(
        "SELECT * FROM item_results WHERE scoring_id = ? AND suite = ? AND unit_id = ?", (sid, suite, unit_id)
    ).fetchone()
    if ir is None:
        raise HTTPException(404, f"no unit {unit_id} in suite {suite} of scoring {sid}")
    item_id = ir["item_id"]
    pack = _pack_for(state(request), _loads(r["pack_ids"], {}), suite)
    inp: dict[str, Any] = {}
    if pack is not None:
        try:
            inp = pack.by_id(item_id).model_dump(mode="json")
        except KeyError:
            inp = {}
    calls = [
        {
            "step": c["step"],
            "seq": c["seq"],
            "request": _loads(c["request"], None),
            "response": _loads(c["response"], None),
            "usage": {
                "prompt_tokens": c["prompt_tokens"],
                "completion_tokens": c["completion_tokens"],
                "reasoning_tokens": c["reasoning_tokens"],
            },
            "finish_reason": c["finish_reason"],
        }
        for c in conn.execute(
            "SELECT * FROM calls WHERE run_id = ? AND suite = ? AND item_id = ? AND superseded = 0"
            " ORDER BY seq, id",
            (run_id, suite, item_id),
        ).fetchall()
    ]
    st_row = conn.execute(
        "SELECT output FROM item_status WHERE run_id = ? AND suite = ? AND item_id = ?",
        (run_id, suite, item_id),
    ).fetchone()
    return {
        "input": inp,
        "calls": calls,
        "delivered": _loads(st_row["output"], None) if st_row is not None else None,
        "judge": _loads(ir["judge"], None),
        "metrics": _loads(ir["metrics"], {}),
        "score": ir["score"],
    }
