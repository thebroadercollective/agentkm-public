"""The runner daemon: ``python -m kmeval.runner`` (plan Rev 2 §3.2; DESIGN §8.2 steps 3-4).

Polls ``runs`` in ``$KMEVAL_DB`` for ``queued`` work (and, at start-up, ``running`` / ``scoring`` runs a dead
daemon left behind). Each run is driven in its own thread: runs whose candidates share a host:port AND a model
name queue behind one another (first in, first out); every other pair runs in parallel (owner, session 140).
For each suite of a run it spawns a FRESH ``python -m kmeval.runner.worker`` (generation) and then a FRESH
``python -m kmeval.runner.score`` (scoring), each with that run's own km.toml as ``KM_TOML``. It signals only
the child PIDs it started.

Preparing a run (first start) writes the run dir: ``run.json`` (the spec every subprocess reads), the per-run
``km.toml`` (D3 / D9 applied to the frozen snapshot) and the APPLIED deviations into ``runs.deviations``. The
candidate identity (root, max_model_len) comes from the stored preflight record (THE canonical shape,
:class:`kmeval.preflight.PreflightRecord`), else from one live ``GET <endpoint>/models``.

The REASONING PROFILE (OI-799): the profile each production alias gets is resolved from the per-run km.toml
through km's one-place table (:mod:`kmeval.reasoning`) and recorded in ``run.json`` (``reasoning``: name +
digest per alias). A run whose profile cannot be resolved FAILS before anything is spawned, and so does a run
whose preflight record verified other profile digests than the run would send. On resume the profile is
re-resolved from the run's km.toml and must match ``run.json``.

Resume (a run that already has ``run.json``: ``/resume`` after a pause, or a run a dead daemon left behind)
REUSES ``run.json`` and the per-run km.toml verbatim — they are never rewritten mid-run. The candidate
identity is re-read live and compared with ``run.json``: a different root or max_model_len FAILS the run
("candidate identity changed across resume"), because the remaining suites would otherwise run under a
different serve than the finished ones (review finding 3).

Status flow: queued -> running (generation) -> scoring (a suite's scoring) -> running (next suite) ... ->
complete | paused | cancelled | failed. Per-suite progress stages: generate -> score -> judge (judge suites)
-> summarise -> done. ``finished_at`` is set on complete / paused / failed (and cleared on resume) so the
elapsed time stops ticking.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path
from typing import Any

import httpx

from kmeval import db, kmpin
from kmeval import reasoning as _reasoning
from kmeval.packs import Pack
from kmeval.preflight import PreflightRecord, resolve_identity
from kmeval.runner import common


class IdentityChanged(RuntimeError):
    """The candidate serve changed between a run's start and its resume."""


class ReasoningRefused(RuntimeError):
    """The run's reasoning profile cannot be resolved, or is not the one its preflight verified / started
    with."""


def resolve_reasoning(km_toml: str | Path, preflight: dict[str, Any] | None = None) -> dict[str, Any]:
    """The run's reasoning record from its km.toml (text or path). Refuses (:class:`ReasoningRefused`) when it
    cannot be resolved, or when ``preflight`` (a stored preflight record's ``reasoning``) names other digests.
    """
    try:
        rec = _reasoning.resolve(km_toml)
    except _reasoning.ReasoningUnresolved as exc:
        raise ReasoningRefused(f"reasoning profile: {exc}") from exc
    verified = _reasoning.alias_digests(preflight)
    if verified and verified != _reasoning.alias_digests(rec):
        raise ReasoningRefused(
            "reasoning profile: the preflight verified "
            f"{_short(verified)} but this run's km.toml gives {_short(_reasoning.alias_digests(rec))} "
            "(re-run the preflight)"
        )
    return rec


def _short(digests: dict[str, str]) -> str:
    return ", ".join(f"{a}@{d[:12]}" for a, d in sorted(digests.items()))


def _log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} kmeval-runner {msg}", flush=True)


def _live_reads(row: Any) -> tuple[tuple[str, int | None], tuple[str, int | None]]:
    """``(v1, engine)``: the candidate's ``/models`` row as listed (``root`` else ``id`` — on a gateway that
    is the ALIAS) and the ENGINE identity resolved as preflight does (``resolve_identity``:
    gateway ``/model/info`` -> engine ``/v1/models``, else model_info, else the listed row)."""
    key = common.read_key(row["key_ref"])
    r = httpx.get(
        row["endpoint_url"].rstrip("/") + "/models",
        headers={"Authorization": f"Bearer {key}"} if key else {},
        timeout=15.0,
    )
    r.raise_for_status()
    rows = [m for m in r.json().get("data", []) if m.get("id") == row["candidate_model"]]
    if len(rows) != 1:
        raise RuntimeError(
            f"candidate /models lists {len(rows)} rows with id {row['candidate_model']!r}; need exactly one"
        )
    m = rows[0]
    mml = m.get("max_model_len")
    v1 = (str(m.get("root") or m["id"]), int(mml) if isinstance(mml, int) else None)
    ident = resolve_identity(row["endpoint_url"], row["candidate_model"], key, v1_entry=m)
    if ident.status == "warn":
        _log(f"identity {row['candidate_model']!r}: {ident.source}: {ident.detail}")
    return v1, (ident.root or v1[0], ident.max_model_len)


def live_identity(row: Any) -> tuple[str, int | None]:
    """``(root, max_model_len)`` of the candidate's ENGINE (never the gateway alias when it can be read)."""
    return _live_reads(row)[1]


def read_candidate_identity(row: Any) -> tuple[str, int | None]:
    """The preflight record's identity when it has one (no network), else the live read. A record written
    before the engine resolution existed (no ``identity_source``) whose root IS the typed alias is re-read."""
    rec = PreflightRecord.parse(row["preflight"])
    legacy_alias = rec.identity_source is None and rec.root == row["candidate_model"]
    if rec.root and not legacy_alias:
        return rec.root, rec.max_model_len
    return live_identity(row)


def snapshot_deviations() -> list[dict[str, Any]]:
    """D1 / D2 from the snapshot's ``.record.json`` (written beside it by ``kmpin snapshot``)."""
    rec = common.snapshot_path().with_suffix(".record.json")
    if not rec.is_file():
        return []
    return list(json.loads(rec.read_text(encoding="utf-8")).get("deviations") or [])


def _resume_spec(conn: Any, row: Any) -> common.RunSpec:
    rdir = common.run_dir(row["id"])
    spec = common.RunSpec.read(rdir)
    if not Path(spec.km_toml).is_file():
        raise RuntimeError(f"resume: the run's km.toml {spec.km_toml} is missing")
    if spec.reasoning is not None:
        was = _reasoning.alias_digests(spec.reasoning)
        now = _reasoning.alias_digests(resolve_reasoning(Path(spec.km_toml)))
        if now != was:
            raise ReasoningRefused(
                "resume: the reasoning profile changed since the run started: "
                f"{_short(was)} -> {_short(now)} (start a new run)"
            )
    try:
        v1, live = _live_reads(row)
    except Exception as exc:  # noqa: BLE001 — the reason goes into the run's error
        raise RuntimeError(
            f"resume: cannot re-read the candidate identity ({type(exc).__name__}: {exc})"
        ) from exc
    started = (spec.candidate_root, spec.max_model_len)
    if live != started and spec.candidate_root == spec.candidate_model and v1 == started:
        # A run prepared before the engine resolution recorded the ALIAS as its identity: compare it the
        # way it was taken (the listed row), so a deploy does not fail it as "changed".
        _log(f"resume {row['id']}: legacy alias identity {spec.candidate_root!r}; compared on /models")
        live = v1
    if live != started:
        raise IdentityChanged(
            "candidate identity changed across resume: the run started on "
            f"root={spec.candidate_root!r} max_model_len={spec.max_model_len}, the endpoint now serves "
            f"root={live[0]!r} max_model_len={live[1]} (start a new run)"
        )
    with db.tx(conn):
        conn.execute(
            "UPDATE runs SET status='running', finished_at=NULL, error=NULL WHERE id=? AND status IN"
            " ('queued','running','scoring')",
            (row["id"],),
        )
    return spec


def prepare_run(conn: Any, row: Any) -> common.RunSpec:
    run_id = row["id"]
    rdir = common.run_dir(run_id)
    if (rdir / "run.json").is_file():
        return _resume_spec(conn, row)
    rec = PreflightRecord.parse(row["preflight"])
    # OI-799: the reasoning profile FIRST, from the frozen snapshot: a run that cannot have one refuses
    # before its run dir is made and before any candidate read (the per-run rows D3 / D9 never touch [llm];
    # checked below).
    snap = common.snapshot_path().read_text(encoding="utf-8")
    reasoning_rec = resolve_reasoning(snap, rec.reasoning)
    rdir.mkdir(parents=True, exist_ok=True)
    root, mml = read_candidate_identity(row)
    # OI-1117: D9 per key, each against its own production value in the frozen snapshot.
    floors = kmpin.window_floors(tomllib.loads(snap))
    window = mml if (mml is not None and kmpin.below_floors(mml, floors)) else None
    per = kmpin.per_run_toml(snap, root, window)
    # The worker's km loads per.text: it must give the same profile as the snapshot did.
    if resolve_reasoning(per.text) != reasoning_rec:
        raise ReasoningRefused(
            "reasoning profile: the per-run km.toml gives another profile than the snapshot"
        )
    toml_path = rdir / "km.toml"
    toml_path.write_text(per.text, encoding="utf-8")
    pack_ids = json.loads(row["pack_ids"])
    for suite in json.loads(row["suites"]):
        try:
            Pack(common.pack_dir(pack_ids[suite]))
        except (OSError, ValueError, KeyError) as exc:
            raise RuntimeError(f"pack for suite {suite!r} unreadable: {exc}") from exc
    # The API wrote only RUN-ANYWAY rows; pack deviations are read from the MANIFEST at results time.
    kept = [
        d
        for d in json.loads(row["deviations"] or "[]")
        if isinstance(d, dict) and d.get("id") in ("RUN-ANYWAY", "T-CORRUPT")
    ]
    corrupt = next((str(d.get("kmeval")) for d in kept if d.get("id") == "T-CORRUPT"), None)
    devs = kept + snapshot_deviations() + [d.model_dump() for d in per.deviations]
    spec = common.RunSpec(
        run_id=run_id,
        candidate_base_url=row["endpoint_url"],
        candidate_model=row["candidate_model"],
        candidate_root=root,
        max_model_len=mml,
        key_ref=row["key_ref"],
        concurrency=int(row["concurrency"]),
        item_width=int(rec.item_width or 1),
        pack_ids=pack_ids,
        km_toml=str(toml_path),
        test_corruption=corrupt,
        reasoning=reasoning_rec,
    )
    with db.tx(conn):
        conn.execute(
            "UPDATE runs SET deviations=?, status='running', finished_at=NULL,"
            " started_at=COALESCE(started_at, ?) WHERE id=?",
            (db.dumps(devs), db.now(), run_id),
        )
    spec.write(rdir)  # LAST: run.json marks a prepared run (a crash before it re-prepares from scratch)
    return spec


def _base_env() -> dict[str, str]:
    return {
        k: v for k, v in os.environ.items() if k not in common.STRIPPED_ENV and k not in common.FORBIDDEN_ENV
    }


def worker_env(spec: common.RunSpec) -> dict[str, str]:
    env = _base_env()
    env["KM_TOML"] = spec.km_toml
    env["KM_LLM_API_KEY"] = "kmeval-identity"
    return env


def scorer_env(spec: common.RunSpec) -> dict[str, str]:
    """The scoring subprocess: the run's km.toml (segmentation / citation profile / languages follow it), the
    judge variables (KMEVAL_JUDGE_*) and KMEVAL_DB as the daemon has them; never a km LLM endpoint."""
    env = _base_env()
    env["KM_TOML"] = spec.km_toml
    return env


def _spawn(
    spec: common.RunSpec, suite: str, module: str, log_name: str, env: dict[str, str], python: str | None
):
    rdir = common.run_dir(spec.run_id)
    out = (rdir / log_name).open("ab")
    return subprocess.Popen(
        [
            python or os.environ.get("KMEVAL_PYTHON") or sys.executable,
            "-m",
            module,
            "--run",
            spec.run_id,
            "--suite",
            suite,
        ],
        env=env,
        stdout=out,
        stderr=subprocess.STDOUT,
        cwd=str(rdir),
    )


def spawn_worker(spec: common.RunSpec, suite: str, python: str | None = None) -> subprocess.Popen[bytes]:
    return _spawn(spec, suite, "kmeval.runner.worker", f"{suite}.log", worker_env(spec), python)


def spawn_scorer(spec: common.RunSpec, suite: str, python: str | None = None) -> subprocess.Popen[bytes]:
    return _spawn(spec, suite, "kmeval.runner.score", f"{suite}.score.log", scorer_env(spec), python)


def _supervise(conn: Any, run_id: str, child: subprocess.Popen[bytes], poll_s: float) -> int:
    """Wait for ``child``; SIGTERM it (the PID we started, never a pattern) when the run is cancelled."""
    termed = False
    while True:
        rc = child.poll()
        if rc is not None:
            return rc
        if not termed and common.run_status(conn, run_id) in ("cancelled", "missing"):
            child.send_signal(signal.SIGTERM)
            termed = True
        time.sleep(poll_s)


def _end(conn: Any, run_id: str, status: str, error: str | None = None) -> str:
    with db.tx(conn):
        conn.execute(
            "UPDATE runs SET status=?, error=COALESCE(?, error), finished_at=COALESCE(finished_at, ?)"
            " WHERE id=?",
            (status, error, db.now(), run_id),
        )
    return status


def _set_status(conn: Any, run_id: str, frm: str, to: str) -> None:
    with db.tx(conn):
        conn.execute("UPDATE runs SET status=? WHERE id=? AND status=?", (to, run_id, frm))


def drive_run(
    conn: Any, run_id: str, *, poll_s: float = 1.0, python: str | None = None, score: bool = True
) -> str:
    """Generate and score every suite of one run; returns the run's final status. ``score=False`` (tests of
    the generation path only) stops after generation: the run completes unscored."""
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        return "missing"
    try:
        spec = prepare_run(conn, row)
    except IdentityChanged as exc:
        _log(f"run {run_id} failed: {exc}")
        return _end(conn, run_id, "failed", str(exc))
    except Exception as exc:  # noqa: BLE001 — a run that cannot be prepared fails with its reason
        _log(f"run {run_id} failed to prepare: {exc}")
        return _end(conn, run_id, "failed", f"prepare: {exc}")
    for suite in json.loads(row["suites"]):
        prog = common.read_progress(conn, run_id).get(suite) or {}
        if prog.get("stage") == "done" or (not score and prog.get("generated")):
            continue
        if not prog.get("generated"):
            child = spawn_worker(spec, suite, python)
            _log(f"run {run_id} suite {suite}: worker pid {child.pid}")
            rc = _supervise(conn, run_id, child, poll_s)
            status = common.run_status(conn, run_id)
            if status == "missing":
                _log(f"run {run_id} was deleted")
                return "missing"
            if rc == common.EXIT_CANCELLED or status == "cancelled":
                _log(f"run {run_id} cancelled")
                return _end(conn, run_id, "cancelled")
            if rc == common.EXIT_PAUSED or status == "paused":
                _log(f"run {run_id} paused at suite {suite}")
                return _end(conn, run_id, "paused")
            if rc != common.EXIT_OK:
                _log(f"run {run_id} suite {suite} worker exited {rc}")
                msg = f"worker {suite} exited {rc} (see the run dir {suite}.log)"
                common.update_progress(conn, run_id, suite, status="failed", last_error=msg)
                return _end(conn, run_id, "failed", msg)
        if not score:
            continue
        status = common.run_status(conn, run_id)
        if status == "paused":
            return _end(conn, run_id, "paused")
        if status in ("cancelled", "missing"):
            return status
        _set_status(conn, run_id, "running", "scoring")
        child = spawn_scorer(spec, suite, python)
        _log(f"run {run_id} suite {suite}: scorer pid {child.pid}")
        rc = _supervise(conn, run_id, child, poll_s)
        status = common.run_status(conn, run_id)
        if status in ("cancelled", "missing"):
            return _end(conn, run_id, "cancelled") if status == "cancelled" else "missing"
        if rc != common.EXIT_OK:
            msg = f"scoring {suite} exited {rc} (see the run dir {suite}.score.log)"
            common.update_progress(conn, run_id, suite, status="failed", last_error=msg)
            _log(f"run {run_id} suite {suite} scorer exited {rc}")
            return _end(conn, run_id, "failed", msg)
        _set_status(conn, run_id, "scoring", "running")
    _log(f"run {run_id} complete")
    return _end(conn, run_id, "complete")


def startable_runs(
    conn: Any, *, include_running: bool, active: dict[str, tuple[str, str]]
) -> list[tuple[str, tuple[str, str]]]:
    """Runs to start now, oldest first, with their serve keys. ``active`` maps the run ids this daemon is
    driving to their keys. A queued run starts unless a run with the same host:port + model holds that key
    (``common.blocking_run``, or a run of ours still winding down after a pause); runs on any other key
    start in parallel. ``include_running`` (daemon start-up only) also resumes the running / scoring runs a
    dead daemon left behind."""
    states = ("queued", "running", "scoring") if include_running else ("queued",)
    rows = conn.execute(
        "SELECT id, status, endpoint_url, candidate_model FROM runs"
        f" WHERE status IN ({','.join('?' * len(states))}) ORDER BY status = 'queued', created_at, id",
        states,
    ).fetchall()
    busy = set(active.values())
    out: list[tuple[str, tuple[str, str]]] = []
    for r in rows:
        rid = str(r["id"])
        key = common.serve_key(r["endpoint_url"], r["candidate_model"])
        if rid in active or key in busy:
            continue
        if r["status"] == "queued" and common.blocking_run(conn, rid) is not None:
            continue
        busy.add(key)
        out.append((rid, key))
    return out


def _drive_in_thread(run_id: str, poll_s: float, python: str | None, score: bool) -> None:
    conn = db.connect(common.db_path())  # one SQLite connection per driving thread
    try:
        drive_run(conn, run_id, poll_s=poll_s, python=python, score=score)
    except Exception as exc:  # noqa: BLE001 — a crashed driver must not leave the run holding its key
        _log(f"run {run_id} driver crashed: {type(exc).__name__}: {exc}")
        _end(conn, run_id, "failed", f"runner: {type(exc).__name__}: {exc}")
    finally:
        conn.close()


def serve(*, once: bool = False, poll_s: float = 2.0, python: str | None = None, score: bool = True) -> int:
    """Poll for work and drive each run in its own thread: runs on different serve keys (host:port + model)
    run in parallel, runs on the same key one at a time in creation order. ``once`` drains the queue (no
    startable run and no run in flight), then returns."""
    conn = db.connect(common.db_path())
    first = True
    idle_logged = False
    active: dict[str, tuple[str, str]] = {}
    threads: dict[str, threading.Thread] = {}
    while True:
        for rid in [r for r, t in threads.items() if not t.is_alive()]:
            threads.pop(rid).join()
            active.pop(rid, None)
        started = startable_runs(conn, include_running=first, active=active)
        first = False
        for rid, key in started:
            _log(f"run {rid}: starting on {key[0]} model {key[1]!r} ({len(active) + 1} in flight)")
            t = threading.Thread(
                target=_drive_in_thread,
                args=(rid, min(poll_s, 1.0), python, score),
                name=f"run-{rid[:8]}",
                daemon=True,
            )
            active[rid] = key
            threads[rid] = t
            t.start()
        if not active:
            if not idle_logged:
                _log("idle")
                idle_logged = True
            if once:
                return 0
        else:
            idle_logged = False
        time.sleep(poll_s)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m kmeval.runner")
    ap.add_argument("--once", action="store_true", help="drain the queue, then exit")
    ap.add_argument("--poll-s", type=float, default=2.0)
    ap.add_argument("--no-score", action="store_true", help="tests only: stop after generation")
    a = ap.parse_args(argv)
    if common.KM_ENV_FILE.exists() and os.environ.get("KMEVAL_ALLOW_KM_ENV_FILE") != "1":
        print(f"refusing: {common.KM_ENV_FILE} exists", file=sys.stderr)
        return common.EXIT_ERROR
    return serve(once=a.once, poll_s=a.poll_s, score=not a.no_score)
