"""One (run, suite) in a FRESH process: ``python -m kmeval.runner.worker --run R --suite S`` (plan §3.2).

A fresh process per (run, suite) because km caches the served-root read for the process's life (prompts.py
``_ROOT_CACHE``) and several other module-level caches (lane report): candidate B must never see A's identity.

Order matters: the identity listener starts and ``KM_LLM_BASE_URL`` points at it BEFORE km is imported, so
every km
identity read in this process (``serving.http_get_json``, ``LLMClient._gateway_info``) asks the listener. Chat
goes
through each item's CaptureTransport. Items run serially (width 1; 2 allowed); concurrency lives in the
transport
semaphore. Resume is item-level: ``done`` items are skipped, an item left ``running`` by a killed worker has
its partial
calls marked ``superseded=1`` (kept for audit, NEW-m5) and is re-run from scratch. Pause / cancel are
run-status flags
read between items.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from kmeval import db
from kmeval.capture import identity
from kmeval.capture.identity import IdentityServer
from kmeval.runner import common


def _log(fh: Any, msg: str) -> None:
    fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}\n")
    fh.flush()


def isolate_environment() -> list[str]:
    """Refuse the coupling env; neutralise /etc/km/env (DESIGN §3, r2-m10). Returns notes for the log."""
    notes: list[str] = []
    for k in common.FORBIDDEN_ENV:
        if os.environ.get(k):
            raise SystemExit(
                f"refusing: {k} is set — the eval runtime never reaches AgentKM's DB or dispatcher"
            )
    for k in ("KM_SYSTEM_PHASE", "KM_EXTRACT_ENDPOINT", "KM_WORKER_INSTANCE"):
        if os.environ.pop(k, None) is not None:
            notes.append(f"stripped {k}")
    if common.KM_ENV_FILE.exists():
        if os.environ.get("KMEVAL_ALLOW_KM_ENV_FILE") != "1":
            raise SystemExit(
                f"refusing: {common.KM_ENV_FILE} exists (install.sh asserts it absent on the eval box)"
            )
        # Dev-box tests only: km's load_config falls back to that file for EVERY key (config.py:139-147). Make
        # it read
        # as absent in this process — the state the eval box is in by construction.
        from km.common import config as km_config

        km_config._parse_env_file = lambda _path: {}  # type: ignore[assignment]  # noqa: SLF001
        notes.append(
            f"{common.KM_ENV_FILE} present: neutralised for this process (KMEVAL_ALLOW_KM_ENV_FILE=1)"
        )
    return notes


def _resume(conn: Any, run_id: str, suite: str, item_ids: list[str]) -> dict[str, str]:
    """Item statuses after resume bookkeeping (interrupted items -> pending, partial calls superseded)."""
    now = db.now()
    with db.tx(conn):
        for iid in item_ids:
            conn.execute(
                "INSERT OR IGNORE INTO item_status (run_id, suite, item_id, status, updated_at)"
                " VALUES (?,?,?,?,?)",
                (run_id, suite, iid, "pending", now),
            )
        interrupted = [
            r["item_id"]
            for r in conn.execute(
                "SELECT item_id FROM item_status WHERE run_id=? AND suite=? AND status='running'",
                (run_id, suite),
            )
        ]
        for iid in interrupted:
            conn.execute(
                "UPDATE calls SET superseded=1 WHERE run_id=? AND suite=? AND item_id=? AND superseded=0",
                (run_id, suite, iid),
            )
            conn.execute(
                "UPDATE item_status SET status='pending', output=NULL, error=NULL, updated_at=? "
                "WHERE run_id=? AND suite=? AND item_id=?",
                (now, run_id, suite, iid),
            )
    return {
        r["item_id"]: r["status"]
        for r in conn.execute(
            "SELECT item_id, status FROM item_status WHERE run_id=? AND suite=?", (run_id, suite)
        )
    }


def _out_tokens(conn: Any, run_id: str, suite: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(completion_tokens),0) FROM calls WHERE run_id=? AND suite=? AND superseded=0",
        (run_id, suite),
    ).fetchone()
    return int(row[0])


def _tell_done(
    conn: Any,
    run_id: str,
    suite: str,
    db_lock: threading.Lock,
    telling: threading.Lock,
    counter: dict[str, int],
) -> None:
    """Write how many items are done. ``telling`` covers the reading and the writing: items end side by side,
    and a thread that read the count earlier must not write it over a later one."""
    with telling:
        common.update_progress(
            conn,
            run_id,
            suite,
            db_lock,
            done=counter["done"],
            out_tokens=_out_tokens(conn, run_id, suite),
        )


def run(run_id: str, suite: str) -> int:
    rdir = common.run_dir(run_id)
    rdir.mkdir(parents=True, exist_ok=True)
    common.trace_files(rdir, f"{suite}.worker")
    log_fh = (rdir / f"{suite}.worker.log").open("a", encoding="utf-8")
    spec = common.RunSpec.read(rdir)
    if os.environ.get("KM_TOML") != spec.km_toml:
        os.environ["KM_TOML"] = spec.km_toml

    # 1. the identity listener, BEFORE km is imported anywhere in this process
    ident = IdentityServer(spec.candidate_root, max_model_len=spec.max_model_len)
    base = ident.start()
    os.environ["KM_LLM_BASE_URL"] = base + "/v1"
    os.environ["KM_LLM_API_KEY"] = "kmeval-identity"
    # km's gateway ledger ignores [paths] (gateway_ledger.DEFAULT_DIR = /srv/km/derived/gateway-ledger, env
    # KM_GATEWAY_LEDGER_DIR): point it into this run's dir, never the production ledger.
    os.environ["KM_GATEWAY_LEDGER_DIR"] = str(rdir / "gateway-ledger")
    # The model behind every alias as km reads it now (R-147-264: a statement, never an engine read): this
    # run's own record, never the host's /srv/km/serve/model-map.json.
    os.environ[identity.MODEL_MAP_ENV] = str(
        identity.write_model_map(rdir / "model-map.json", spec.candidate_root, spec.max_model_len)
    )
    for note in isolate_environment():
        _log(log_fh, note)

    from km.common.config import load_config
    from km.common.llm import LLMClient

    from kmeval.capture.transport import CaptureTransport
    from kmeval.packs import Pack
    from kmeval.suites import SuiteContext, check_pack_for, run_item_for

    cfg = load_config(env_file=Path("/nonexistent/kmeval"))
    if cfg.dispatch_url or cfg.database_url:
        raise SystemExit("refusing: the per-run config resolved a dispatcher or a DSN")
    if unstated := identity.unstated_aliases(cfg, spec.candidate_root):
        raise SystemExit(
            f"refusing: km does not read the candidate as the model behind {unstated}: answers would be "
            "written with another prompt than production's"
        )
    conn = db.connect(common.db_path())
    db_lock = threading.Lock()
    pack = Pack(common.pack_dir(spec.pack_ids[suite]))
    try:
        check_pack_for(suite, pack, cfg)
    except ValueError as exc:
        raise SystemExit(f"refusing: {exc}") from exc
    api_key = common.read_key(spec.key_ref)
    sem = threading.Semaphore(max(1, int(spec.concurrency)))
    run_item = run_item_for(suite)
    items = list(pack.items)
    with db_lock:
        statuses = _resume(conn, run_id, suite, [i.item_id for i in items])
    todo = [i for i in items if statuses.get(i.item_id) == "pending"]
    done = sum(1 for s in statuses.values() if s in ("done", "failed"))
    _log(
        log_fh,
        f"start run={run_id} suite={suite} pid={os.getpid()} identity={base} todo={len(todo)} done={done}",
    )
    common.update_progress(
        conn,
        run_id,
        suite,
        db_lock,
        stage="generate",
        status="running",
        done=done,
        total=len(items),
        out_tokens=_out_tokens(conn, run_id, suite),
        plan_tokens=pack.manifest.budget_output_tokens,
        pid=os.getpid(),
        # the ETA basis (this worker's start and the items already done then: a resumed run's earlier items
        # never inflate the rate)
        gen_started_at=time.time(),
        done_at_start=done,
    )
    stop: dict[str, int] = {}
    counter = {"done": done}
    telling = threading.Lock()

    def one(item: Any) -> None:
        with db_lock:
            st = common.run_status(conn, run_id)
        if st in ("paused", "cancelled"):
            stop.setdefault("code", common.EXIT_PAUSED if st == "paused" else common.EXIT_CANCELLED)
            return
        if stop:
            return
        with db_lock, db.tx(conn):
            conn.execute(
                "UPDATE item_status SET status='running', updated_at=?"
                " WHERE run_id=? AND suite=? AND item_id=?",
                (db.now(), run_id, suite, item.item_id),
            )
        transport = CaptureTransport(
            run_id=run_id,
            suite=suite,
            item_id=item.item_id,
            conn=conn,
            candidate_base_url=spec.candidate_base_url,
            candidate_model=spec.candidate_model,
            api_key=api_key,
            semaphore=sem,
            db_lock=db_lock,
            corrupt=spec.test_corruption,
        )
        llm = LLMClient(config=cfg, transport=transport)
        ctx = SuiteContext(
            cfg=cfg,
            llm=llm,
            item_dir=rdir / "items" / suite / item.item_id,
            run_id=run_id,
            log=lambda m: _log(log_fh, m),
        )
        status, output, error = "done", None, None
        try:
            output = db.dumps(run_item(item, ctx))
        except Exception as exc:  # noqa: BLE001 — an item failure is recorded, the run goes on
            status, error = "failed", f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"
            _log(log_fh, f"item {item.item_id} FAILED: {type(exc).__name__}: {exc}")
        finally:
            llm.close()
        with db_lock, db.tx(conn):
            conn.execute(
                "UPDATE item_status SET status=?, output=?, error=?, updated_at=? "
                "WHERE run_id=? AND suite=? AND item_id=?",
                (status, output, error, db.now(), run_id, suite, item.item_id),
            )
            counter["done"] += 1
            unknown = conn.execute(
                "SELECT COUNT(*) FROM calls WHERE run_id=? AND suite=? AND item_id=? AND step='unknown'"
                " AND superseded=0",
                (run_id, suite, item.item_id),
            ).fetchone()[0]
        if unknown:
            # The capture no longer knows a request this km tree sends, so the issue counts and the call
            # metrics
            # would be silently wrong: the run stops here instead of finishing with a clean-looking result.
            stop.setdefault("code", common.EXIT_ERROR)
            _log(log_fh, f"item {item.item_id}: {unknown} call(s) of an UNKNOWN step; kmeval is behind km")
        _tell_done(conn, run_id, suite, db_lock, telling, counter)
        _log(log_fh, f"item {item.item_id} {status} calls={transport.recorded}")

    # Items run up to the run's concurrency at once: an item's own calls are often strictly sequential
    # (an extract item = one frozen batch -> one call per pass), so serial items left a 4-slot endpoint
    # with one request in flight (owner report, first candidate run). The transport semaphore still caps
    # the in-flight calls.
    width = max(1, int(spec.concurrency), int(spec.item_width or 1))
    if width == 1:
        for it in todo:
            one(it)
            if stop:
                break
    else:
        with ThreadPoolExecutor(max_workers=width) as ex:
            list(ex.map(one, todo))
    if ident.bypass:
        _log(
            log_fh,
            f"CAPTURE BYPASS: {len(ident.bypass)} POST(s) reached the identity listener: {ident.bypass}",
        )
    ident.stop()
    code = stop.get("code", common.EXIT_OK)
    if ident.bypass and code == common.EXIT_OK:
        code = common.EXIT_ERROR
    # Generation done -> the next stage is scoring (the daemon runs it in its own process); ``generated`` is
    # the
    # daemon's resume marker. Paused / cancelled / failed keep stage "generate" with a per-suite status (C7).
    fields: dict[str, Any] = (
        {"stage": "score", "generated": True, "status": "running"}
        if code == common.EXIT_OK
        else {
            "status": {common.EXIT_PAUSED: "pending", common.EXIT_CANCELLED: "skipped"}.get(code, "failed"),
        }
    )
    common.update_progress(
        conn,
        run_id,
        suite,
        db_lock,
        identity_gets=len(ident.gets),
        bypass=len(ident.bypass),
        **fields,
    )
    _log(log_fh, f"exit {code}")
    return code


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m kmeval.runner.worker")
    ap.add_argument("--run", required=True)
    ap.add_argument("--suite", required=True)
    a = ap.parse_args(argv)
    try:
        with common.PidFile(common.run_dir(a.run) / f"{a.suite}.pid"):
            return run(a.run, a.suite)
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        return common.EXIT_ERROR if not isinstance(exc.code, int) else exc.code


if __name__ == "__main__":
    sys.exit(main())
