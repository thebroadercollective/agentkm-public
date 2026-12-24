"""Login/logout, registry, packs, preflight and compare routes."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from kmeval.api.auth import COOKIE, check_password
from kmeval.api.deps import get_conn, require_auth, state
from kmeval.api.schemas import LoginIn, PreflightIn
from kmeval.compare import compare
from kmeval.packs import Deviation
from kmeval.preflight import PreflightRecord, PreflightReport
from kmeval.registry import LANGUAGES, SUITES
from kmeval.scoring import current_scoring, unit_scores

public = APIRouter(prefix="/api")
router = APIRouter(prefix="/api", dependencies=[Depends(require_auth)])
Conn = Annotated[sqlite3.Connection, Depends(get_conn)]

CHECK_LABELS = {
    "models": "Model listed; context window",
    "reasoning_profile": "Reasoning profile resolved (km.common.reasoning)",
    "json_schema": "Strict json_schema honoured",
    "repetition_detection": "repetition_detection supported",
    "thinking_absent": "Thinking with the key absent",
    "thinking_false": "Thinking off (enable_thinking=false)",
    "thinking_true": "Thinking on (enable_thinking=true)",
    "thinking_token_budget": "thinking_token_budget honoured",
    "native_finish_reason": "Native finish reason exposed",
}


# ---------------------------------------------------------------------------------------------- auth


@public.post("/login")
def login(body: LoginIn, request: Request, response: Response) -> dict[str, bool]:
    st = state(request)
    if not check_password(body.password, st.settings.admin_password_hash):
        raise HTTPException(401, "wrong password")
    response.set_cookie(
        COOKIE,
        st.signer.issue(),
        max_age=st.signer.ttl_s,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return {"ok": True}


@router.post("/logout")
def logout(request: Request, response: Response) -> dict[str, bool]:
    state(request).signer.revoke(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax")
    return {"ok": True}


# ---------------------------------------------------------------------------------------------- registry


@router.get("/registry")
def registry() -> dict[str, Any]:
    return {
        "suites": {k: v.model_dump(mode="json") for k, v in SUITES.items()},
        "languages": list(LANGUAGES),
    }


# ---------------------------------------------------------------------------------------------- packs


@router.get("/packs")
def packs_list(request: Request) -> list[dict[str, Any]]:
    """Every installed pack; ``default`` marks the one a new run of its suite uses (``PackStore.newest``)."""
    store = state(request).packs
    default = {p.manifest.pack_id for s in SUITES if (p := store.newest(s)) is not None}
    out: list[dict[str, Any]] = []
    for p in store.installed():
        m = p.manifest.model_dump(mode="json")
        out.append(
            {
                **{
                    k: m[k]
                    for k in (
                        "pack_id",
                        "suite",
                        "version",
                        "km_sha",
                        "also_km_shas",
                        "counts",
                        "deviations",
                        "budget_output_tokens",
                        "calibration",
                        "judge",
                    )
                },
                "installed_at": p.installed_at,
                "default": p.manifest.pack_id in default,
            }
        )
    out.sort(key=lambda r: (r["suite"], -r["version"], r["pack_id"]))
    return out


@router.get("/packs/{pack_id}")
def pack_manifest(pack_id: str, request: Request) -> dict[str, Any]:
    p = state(request).packs.find(pack_id)
    if p is None:
        raise HTTPException(404, f"no installed pack {pack_id}")
    return p.manifest.model_dump(mode="json")


# ---------------------------------------------------------------------------------------------- preflight


def preflight_json(rep: PreflightReport) -> dict[str, Any]:
    """kmeval.preflight's report -> THE canonical record (:class:`kmeval.preflight.PreflightRecord`)."""
    root: Any = None
    window: Any = None
    try:
        data = rep.check("models").data
        root, window = data.get("root"), data.get("max_model_len")
    except KeyError:
        pass
    proposed: list[dict[str, Any]] = []
    if rep.d9_override is not None:
        # OI-1117: one proposed D9 per window key the served window is below, each against its own
        # production value.
        for dotted, floor in rep.d9_floors.items():
            table, _, leaf = dotted.rpartition(".")
            proposed.append(
                Deviation(
                    id="D9",
                    title="Context-window override",
                    key=f"[{table}].{leaf}",
                    production=str(floor),
                    kmeval=str(rep.d9_override),
                    reason=(
                        f"The candidate serves max_model_len {rep.d9_override} < {floor} ([{table}].{leaf}); "
                        "the run's km.toml copy uses the served window so overflow paths do not fire as "
                        "model faults."
                    ),
                ).model_dump(mode="json")
            )
    ident = PreflightRecord.identity_fields(rep)
    return PreflightRecord(
        root=root if isinstance(root, str) else None,
        max_model_len=window if isinstance(window, int) else None,
        alias=ident.get("alias"),
        identity_source=ident.get("identity_source"),
        checks=[
            {
                "id": c.id,
                "label": CHECK_LABELS.get(c.id, c.id),
                "status": c.status,
                "detail": c.detail,
                "blocks": list(c.blocks) if c.status == "fail" else [],
            }
            for c in rep.checks
        ],
        proposed_deviations=proposed,
        reasoning=rep.reasoning,
    ).to_json()


@router.post("/preflight")
def preflight(body: PreflightIn, request: Request) -> dict[str, Any]:
    # Sync route: FastAPI runs it in its threadpool. The key is passed through for this call only.
    rep = state(request).preflight_fn(body.endpoint_url, body.candidate_model, body.api_key)
    return preflight_json(rep)


# ---------------------------------------------------------------------------------------------- compare


@router.get("/compare")
def compare_route(
    conn: Conn,
    runs: Annotated[str, Query(min_length=1)],
    reference: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    ids = [r.strip() for r in runs.split(",") if r.strip()]
    ref = reference or (ids[0] if ids else "")
    for r in ids:
        if conn.execute("SELECT 1 FROM runs WHERE id = ?", (r,)).fetchone() is None:
            raise HTTPException(404, f"no run {r}")
    try:
        out = compare(conn, ids, ref)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    mark_untested(conn, out)
    return out


def _unit_values(
    conn: sqlite3.Connection, sid: str, suite: str, metric_id: str, lang: str
) -> dict[str, float | None]:
    """Per-unit values of one metric (the unit score for the headline), as kmeval.compare reads them."""
    if metric_id == SUITES[suite].headline:
        return dict(unit_scores(conn, sid, suite, lang))
    q = "SELECT unit_id, metrics FROM item_results WHERE scoring_id = ? AND suite = ?"
    args: list[Any] = [sid, suite]
    if lang != "all":
        q += " AND language = ?"
        args.append(lang)
    out: dict[str, float | None] = {}
    for r in conn.execute(q, args):
        v = json.loads(r["metrics"] or "{}").get(metric_id)
        out[r["unit_id"]] = float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None
    return out


def _has_paired_basis(a: Mapping[str, float | None], b: Mapping[str, float | None]) -> bool:
    """The precondition kmeval.compare's paired test needs: the same non-empty unit set, every value set."""
    return bool(a) and set(a) == set(b) and all(a[u] is not None and b[u] is not None for u in a)


def mark_untested(conn: sqlite3.Connection, out: dict[str, Any]) -> None:
    """v1.3 (UI review M4): ``sig_vs_ref`` is ``null`` on a candidate cell where NO paired test was made
    (no value, or no per-unit basis: pooled rates, totals, counts) and stays ``false`` only where the paired
    95% CI includes 0. kmeval.compare returns False for both; this tells them apart without touching it."""
    ref = out.get("reference")
    sids = {r["id"]: current_scoring(conn, r["id"]) for r in out.get("runs", [])}
    ref_sid = sids.get(ref) if isinstance(ref, str) else None
    for suite, block in out.get("suites", {}).items():
        for metric_id, by_lang in block.get("metrics", {}).items():
            for lang, rows in by_lang.items():
                for row in rows:
                    if row["run"] == ref or row["sig_vs_ref"]:
                        continue
                    sid = sids.get(row["run"])
                    if row["value"] is None or sid is None or ref_sid is None:
                        row["sig_vs_ref"] = None
                        continue
                    a = _unit_values(conn, sid, suite, metric_id, lang)
                    b = _unit_values(conn, ref_sid, suite, metric_id, lang)
                    if not _has_paired_basis(a, b):
                        row["sig_vs_ref"] = None
