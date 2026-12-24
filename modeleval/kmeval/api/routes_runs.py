"""Run lifecycle routes: create, list, detail, progress, pause/resume/cancel, save, delete, rescore."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import uuid
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import ValidationError

from kmeval import db
from kmeval.api.deps import AppState, ScorerUnavailable, get_conn, require_auth, state
from kmeval.api.schemas import RunIn, SaveIn
from kmeval.compare import run_summary
from kmeval.fingerprint import by_suite
from kmeval.packs import Deviation, Manifest, Pack
from kmeval.preflight import PreflightRecord
from kmeval.registry import SUITES
from kmeval.runner.common import blocking_run, live_run_pids
from kmeval.scoring import SuiteScorer, rescore

router = APIRouter(prefix="/api", dependencies=[Depends(require_auth)])
Conn = Annotated[sqlite3.Connection, Depends(get_conn)]

TERMINAL = ("complete", "failed", "cancelled")
NON_TERMINAL = ("queued", "running", "paused", "scoring")
BUSY = ("running", "scoring")  # the runner is writing: delete / rescore refused
LOG_TAIL = 20


def _loads(s: str | None, default: Any) -> Any:
    return json.loads(s) if s else default


def run_row(conn: sqlite3.Connection, run_id: str) -> sqlite3.Row:
    r = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    if r is None:
        raise HTTPException(404, f"no run {run_id}")
    return r


def _key_path(st: AppState, key_ref: str | None) -> Path | None:
    if not key_ref or st.settings.keys_dir is None:
        return None
    return st.settings.keys_dir / key_ref


def _write_key(keys_dir: Path, run_id: str, api_key: str) -> str:
    keys_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    ref = f"{run_id}.key"
    fd = os.open(keys_dir / ref, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, api_key.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(keys_dir / ref, 0o600)  # umask-proof
    return ref


def pack_deviations(st: AppState, pack_ids: dict[str, str], suites: list[str] | None = None) -> list[Any]:
    out: list[Any] = []
    for suite, pid in pack_ids.items():
        if suites is not None and suite not in suites:
            continue
        ip = st.packs.find(pid)
        if ip is not None:
            out += [d.model_dump(mode="json") for d in ip.manifest.deviations]
    return out


def merge_deviations(*lists: list[Any]) -> list[Any]:
    """Concatenate; the first occurrence of an (id, suite, key) triple wins (RUN-ANYWAY rows differ by suite;
    one deviation id can override several km.toml keys, e.g. D1 / D9)."""
    seen: set[tuple[str, Any, Any]] = set()
    out: list[Any] = []
    for lst in lists:
        for d in lst:
            did = d.get("id") if isinstance(d, dict) else None
            if did is not None:
                k = (did, d.get("suite"), d.get("key"))
                if k in seen:
                    continue
                seen.add(k)
            out.append(d)
    return out


def run_deviations_for(run_devs: list[Any], suite: str) -> list[Any]:
    """A run deviation carrying a ``suite`` (RUN-ANYWAY) applies to that suite only; others to every suite."""
    return [d for d in run_devs if not (isinstance(d, dict) and d.get("suite") not in (None, suite))]


def run_anyway_row(suite: str, preflight: PreflightRecord | None) -> dict[str, Any]:
    """The RUN-ANYWAY deviation (v1.1 C1) with a readable title and reason (v1.3, UI review B1): the reason
    names the preflight checks that blocked the suite when the stored preflight carries them."""
    endpoint = SUITES[suite].endpoint
    blocked: list[str] = []
    if preflight is not None:
        for c in preflight.checks:
            if c.get("status") == "fail" and suite in (c.get("blocks") or []):
                blocked.append(str(c.get("label") or c.get("id") or "?"))
    why = f" (failed: {', '.join(blocked)})" if blocked else ""
    return {
        "id": "RUN-ANYWAY",
        "suite": suite,
        "title": f"Ran {endpoint} although the preflight blocked it",
        "reason": f"The user chose to run {endpoint} anyway{why}; its results may not reflect production.",
    }


def _no_pack(m: Manifest, pin: str) -> str:
    return (
        f"{SUITES[m.suite].endpoint} has no pack for the AgentKM on this server ({pin[:12]}): its newest,"
        f" {m.pack_id}, was made for {m.km_sha[:12]}. An old pack can be read, not run again. Untick"
        f" {SUITES[m.suite].endpoint} to run the others"
    )


# ---------------------------------------------------------------------------------------------- create / list


@router.post("/runs", status_code=201)
def create_run(body: RunIn, conn: Conn, request: Request) -> dict[str, str]:
    st = state(request)
    suites = list(dict.fromkeys(body.suites))
    unknown = [s for s in suites if s not in SUITES]
    if unknown:
        raise HTTPException(422, f"unknown suites: {unknown}")
    given = body.pack_ids or {}
    extra = sorted(set(given) - set(suites))
    if extra:
        raise HTTPException(422, f"pack_ids given for suites not requested: {extra}")
    pack_ids: dict[str, str] = {}
    chosen: list[Manifest] = []
    for s in suites:
        if s in given:
            ip = st.packs.find(given[s])
            if ip is None:
                raise HTTPException(422, f"pack {given[s]} is not installed")
            if ip.manifest.suite != s:
                raise HTTPException(422, f"pack {given[s]} is a {ip.manifest.suite} pack, not {s}")
        else:
            ip = st.packs.newest(s)
            if ip is None:
                raise HTTPException(422, f"{SUITES[s].endpoint}: this server has no pack for it")
        pack_ids[s] = ip.manifest.pack_id
        chosen.append(ip.manifest)
    # A run is recorded under the INSTALLED km (the tree it runs), and only on packs made for that km or
    # shown to be unchanged under it: a pack of another pin would label a new measurement as an old one.
    # Without a pin marker (a dev tree) the chosen packs must agree among themselves.
    pinned = st.settings.pinned_sha()
    pin = pinned or max(chosen, key=lambda m: m.version).km_sha
    if stale := [m for m in chosen if not m.accepts(pin)]:
        raise HTTPException(422, "; ".join(_no_pack(m, pin) for m in stale))
    # The preflight is stored as THE canonical record (the daemon reads root / max_model_len / item_width from
    # it). Its proposed deviations are validated but NOT copied into runs.deviations: the daemon writes the
    # APPLIED per-run rows (D3 / D9) when it prepares the run, so a results page shows one D9 record (review
    # 8).
    preflight: PreflightRecord | None = None
    if body.preflight is not None:
        try:
            preflight = PreflightRecord.parse(body.preflight)
            for d in preflight.proposed_deviations:
                Deviation.model_validate(d)
        except ValidationError as e:
            raise HTTPException(422, "preflight: not a valid preflight record / Deviation") from e
    run_devs: list[Any] = []
    bad_anyway = sorted(set(body.run_anyway) - set(suites))
    if bad_anyway:
        raise HTTPException(422, f"run_anyway names suites not requested: {bad_anyway}")
    run_devs += [run_anyway_row(s, preflight) for s in suites if s in body.run_anyway]
    if body.test_corruption is not None:
        run_devs.append(
            {
                "id": "T-CORRUPT",
                "title": {
                    "truncate-system": "TEST-ONLY known-bad arm: system prompts cut to a quarter",
                    "drop-system": "TEST-ONLY known-bad arm: every system prompt removed",
                    "wrong-chunk": "TEST-ONLY known-bad arm: chunk texts rotated between chunk ids",
                }[body.test_corruption],
                "kmeval": body.test_corruption,
                "reason": "calibration C3 (DESIGN §11); never a candidate result",
            }
        )
    run_id = uuid.uuid4().hex
    key_ref: str | None = None
    if body.api_key:
        if st.settings.keys_dir is None:
            raise HTTPException(503, "KMEVAL_KEYS is not configured; cannot store the API key")
        key_ref = _write_key(st.settings.keys_dir, run_id, body.api_key)
    try:
        conn.execute(
            "INSERT INTO runs (id, created_at, status, model_name, quantization, endpoint_url,"
            " candidate_model,"
            " key_ref, suites, pack_ids, km_sha, suite_fingerprints, concurrency, preflight, deviations)"
            " VALUES (?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                db.now(),
                body.model_name,
                body.quantization,
                body.endpoint_url,
                body.candidate_model,
                key_ref,
                db.dumps(suites),
                db.dumps(pack_ids),
                pin[:12],
                db.dumps(by_suite(chosen)),
                body.concurrency,
                db.dumps(preflight.to_json()) if preflight is not None else None,
                db.dumps(run_devs),
            ),
        )
    except BaseException:
        kp = _key_path(st, key_ref)
        if kp is not None:
            kp.unlink(missing_ok=True)
        raise
    return {"id": run_id}


@router.get("/runs")
def list_runs(
    conn: Conn,
    saved: Annotated[int | None, Query(ge=0, le=1)] = None,
    q: Annotated[str | None, Query()] = None,
) -> list[dict[str, Any]]:
    sql = "SELECT id FROM runs WHERE 1 = 1"
    args: list[Any] = []
    if saved is not None:
        sql += " AND saved = ?"
        args.append(saved)
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        sql += (
            " AND (name LIKE ? ESCAPE '\\' OR model_name LIKE ? ESCAPE '\\'"
            " OR quantization LIKE ? ESCAPE '\\' OR candidate_model LIKE ? ESCAPE '\\'"
            " OR description LIKE ? ESCAPE '\\')"
        )
        args += [like] * 5
    sql += " ORDER BY created_at DESC, id"
    return [run_summary(conn, r["id"]) for r in conn.execute(sql, args).fetchall()]


@router.get("/runs/{run_id}")
def run_detail(run_id: str, conn: Conn, request: Request) -> dict[str, Any]:
    r = run_row(conn, run_id)
    pack_ids = _loads(r["pack_ids"], {})
    return {
        **run_summary(conn, run_id),
        "preflight": _loads(r["preflight"], None),
        "error": r["error"],  # v1.3: why a failed run stopped (runner-written ``runs.error``), else null
        "deviations": merge_deviations(
            pack_deviations(state(request), pack_ids), _loads(r["deviations"], [])
        ),
        "scorings": [
            {
                "id": s["id"],
                "judge_id": s["judge_id"],
                "scorer_version": s["scorer_version"],
                "created_at": s["created_at"],
                "current": bool(s["current"]),
            }
            for s in conn.execute(
                "SELECT * FROM scorings WHERE run_id = ? ORDER BY created_at, id", (run_id,)
            ).fetchall()
        ],
    }


# ---------------------------------------------------------------------------------------------- progress


def _log_line(c: sqlite3.Row) -> str:
    head = f"{c['suite']} {c['item_id']} {c['step']}#{c['seq']}"
    if c["error"]:
        code = f" HTTP {c['status_code']}" if c["status_code"] is not None else ""
        return f"{head}: error{code}: {str(c['error'])[:300]}"
    native = f" (native {c['native_finish']})" if c["native_finish"] else ""
    return f"{head}: finish_reason={c['finish_reason']}{native}"


@router.get("/runs/{run_id}/progress")
def progress(run_id: str, conn: Conn, request: Request) -> dict[str, Any]:
    r = run_row(conn, run_id)
    st = state(request)
    stored = _loads(r["progress"], {})
    suites: dict[str, Any] = {}
    for suite, pid in _loads(r["pack_ids"], {}).items():
        ip = st.packs.find(pid)
        total = sum(ip.manifest.counts.values()) if ip is not None else 0
        base: dict[str, Any] = {
            "status": "pending",
            "stage": "preflight",
            "done": 0,
            "total": total,
            "out_tokens": 0,
            "plan_tokens": ip.manifest.budget_output_tokens if ip is not None else 0,
            "issues": {},
        }
        got = stored.get(suite)
        suites[suite] = {**base, **got} if isinstance(got, dict) else base
    now = db.now()
    live = {
        row["suite"]: row
        for row in conn.execute(
            "SELECT suite, SUM(ended_at IS NOT NULL) AS done_calls,"
            " SUM(ended_at IS NULL AND error IS NULL) AS running_calls,"
            " MIN(CASE WHEN ended_at IS NULL AND error IS NULL THEN started_at END) AS oldest_running,"
            " COALESCE(SUM(completion_tokens), 0) AS tokens,"
            " SUM(ended_at IS NOT NULL AND status_code = 200 AND error IS NULL"
            " AND completion_tokens IS NULL) AS uncounted"
            " FROM calls WHERE run_id = ? AND superseded = 0 GROUP BY suite",
            (run_id,),
        )
    }
    for suite, sp in suites.items():
        lv = live.get(suite)
        if lv is not None:
            sp["calls_done"] = int(lv["done_calls"] or 0)
            sp["calls_running"] = int(lv["running_calls"] or 0)
            sp["oldest_running_s"] = (
                round(now - float(lv["oldest_running"]), 1) if lv["oldest_running"] is not None else None
            )
            # finished calls' tokens, live (the stored figure only moves when an item finishes)
            sp["out_tokens"] = max(int(sp.get("out_tokens") or 0), int(lv["tokens"] or 0))
            # calls whose serve gave no token count: the figure above is then only a part
            sp["calls_uncounted"] = int(lv["uncounted"] or 0)
        sp["eta_s"] = _eta(sp, now) if r["status"] == "running" else None
    start = r["started_at"]
    end = r["finished_at"] if r["finished_at"] is not None else now
    elapsed = max(0.0, end - start) if start is not None else 0.0
    # native_finish is compact JSON ({"stop_reason": "repetition_detected"}, capture/transport.py): match the
    # value inside it. The adjudication 1-token probe always ends on "length" by design: never an error line.
    rows = conn.execute(
        "SELECT * FROM calls WHERE run_id = ? AND superseded = 0 AND (error IS NOT NULL OR status_code >= 400"
        " OR (finish_reason IS NOT NULL AND finish_reason != 'stop' AND step != 'adj-probe')"
        " OR native_finish LIKE '%repetition_detected%') ORDER BY id DESC LIMIT ?",
        (run_id, LOG_TAIL),
    ).fetchall()
    behind = blocking_run(conn, run_id) if r["status"] == "queued" else None
    return {
        "status": r["status"],
        "error": r["error"],  # v1.3: the run-level error (prepare / worker exit / scoring exit), else null
        # v1.5: a queued run waits only for a run on the same host:port AND model (runner/common.serve_key)
        "queued_behind": (
            {
                "id": behind["id"],
                "model_name": behind["model_name"],
                "name": behind["name"],
                "status": behind["status"],
            }
            if behind is not None
            else None
        ),
        "suites": suites,
        "elapsed_s": elapsed,
        "log_tail": [_log_line(c) for c in reversed(rows)],
    }


#: an ETA needs this many items finished by the current worker AND this share of the suite
ETA_MIN_ITEMS = 2
ETA_MIN_SHARE = 0.10


def _eta(sp: dict[str, Any], now: float) -> float | None:
    """Seconds of GENERATION left for a running suite, from the items this worker finished; None until
    enough are done (``ETA_MIN_ITEMS`` and ``ETA_MIN_SHARE`` of the suite) or outside the generate stage."""
    if sp.get("stage") != "generate" or sp.get("status") != "running":
        return None
    t0, total, done = sp.get("gen_started_at"), int(sp.get("total") or 0), int(sp.get("done") or 0)
    base = int(sp.get("done_at_start") or 0)
    finished = done - base
    if not isinstance(t0, int | float) or total <= 0 or done >= total:
        return None
    if finished < ETA_MIN_ITEMS or finished < ETA_MIN_SHARE * total:
        return None
    rate = finished / max(1.0, now - float(t0))  # items per second, this worker
    return round((total - done) / rate, 0)


# ---------------------------------------------------------------------------------------------- control


def _transition(
    conn: sqlite3.Connection, run_id: str, frm: tuple[str, ...], to: str, verb: str
) -> dict[str, str]:
    r = run_row(conn, run_id)
    marks = ",".join("?" * len(frm))
    extra = ", finished_at = coalesce(finished_at, ?)" if to == "cancelled" else ""
    args: list[Any] = [to]
    if extra:
        args.append(db.now())
    cur = conn.execute(
        f"UPDATE runs SET status = ?{extra} WHERE id = ? AND status IN ({marks})", (*args, run_id, *frm)
    )
    if cur.rowcount != 1:
        now = conn.execute("SELECT status FROM runs WHERE id = ?", (run_id,)).fetchone()
        raise HTTPException(409, f"cannot {verb} a run that is {now['status'] if now else r['status']}")
    return {"id": run_id, "status": to}


@router.post("/runs/{run_id}/pause")
def pause(run_id: str, conn: Conn) -> dict[str, str]:
    return _transition(conn, run_id, ("queued", "running"), "paused", "pause")


@router.post("/runs/{run_id}/resume")
def resume(run_id: str, conn: Conn) -> dict[str, str]:
    return _transition(conn, run_id, ("paused",), "queued", "resume")


@router.post("/runs/{run_id}/cancel")
def cancel(run_id: str, conn: Conn) -> dict[str, str]:
    return _transition(conn, run_id, NON_TERMINAL, "cancelled", "cancel")


@router.post("/runs/{run_id}/save")
def save(run_id: str, body: SaveIn, conn: Conn) -> dict[str, Any]:
    run_row(conn, run_id)
    try:
        db.validate_save(body.name, body.description)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    conn.execute(
        "UPDATE runs SET saved = 1, name = ?, description = ? WHERE id = ?",
        (body.name.strip(), body.description, run_id),
    )
    return run_summary(conn, run_id)


@router.delete("/runs/{run_id}")
def delete(run_id: str, conn: Conn, request: Request) -> dict[str, Any]:
    """Delete a run: its rows (cascade), its key file and its run directory (item scratch with corpus text,
    logs, the gateway ledger). Refused while the runner is writing (status running / scoring) AND while any
    worker or scoring process of the run is still alive: pause / cancel are only honoured between items, so a
    paused or cancelled run can have a live process for minutes (review finding 6)."""
    st = state(request)
    r = run_row(conn, run_id)
    rdir = st.settings.runs_dir / run_id if st.settings.runs_dir is not None else None
    if rdir is not None:
        alive = live_run_pids(rdir)
        if alive:
            raise HTTPException(
                409, f"cannot delete: {len(alive)} runner process(es) of this run are still working; wait"
            )
    marks = ",".join("?" * len(BUSY))
    cur = conn.execute(f"DELETE FROM runs WHERE id = ? AND status NOT IN ({marks})", (run_id, *BUSY))
    if cur.rowcount != 1:
        raise HTTPException(409, f"cannot delete a run that is {r['status']}; cancel it first")
    kp = _key_path(st, r["key_ref"])
    if kp is not None:
        kp.unlink(missing_ok=True)
    if rdir is not None and rdir.exists():
        shutil.rmtree(rdir)
    return {"id": run_id, "deleted": True}


@router.post("/runs/{run_id}/rescore")
def rescore_route(run_id: str, conn: Conn, request: Request) -> dict[str, str]:
    st = state(request)
    r = run_row(conn, run_id)
    if r["status"] not in TERMINAL:
        raise HTTPException(409, f"cannot rescore a run that is {r['status']}")
    scorers: dict[str, tuple[Pack, SuiteScorer]] = {}
    for suite, pid in _loads(r["pack_ids"], {}).items():
        pack = st.packs.load(pid)
        if pack is None:
            raise HTTPException(409, f"pack {pid} is no longer installed")
        try:
            scorers[suite] = (pack, st.scorer_factory(suite, pack))
        except ScorerUnavailable as e:
            raise HTTPException(501, str(e)) from e
    try:
        sid = rescore(conn, run_id, scorers)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return {"scoring_id": sid}
