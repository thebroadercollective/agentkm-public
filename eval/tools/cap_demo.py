#!/usr/bin/env python3
"""CAP demonstration driver (R-118-15; PREREG ``eval/packs/cap/PREREG-cap.md``).

Re-runs the FC-2 frozen 85-figure sample (lane FC, session 110) under the v2 figure prompt at
three values of ``[ocr].figure_max_tokens`` — 512 (the CONTROL, today's value, the known-worse
arm), 1024 and 2048 — through the PRODUCTION figure stage, by REUSING the FC-2 driver
(``eval/tools/fc2_demo.py``, tag ``fc2-prereg``) unchanged: ``fc2_demo.run_one`` builds the
throwaway tree, sets ``[ocr].figure_prompt_path`` in a deep copy, runs
``prepare_figures(sha, ctx, force=True)``, checks the v2 targets against the pinned map and the
fence-count invariant. This driver adds ONLY:

  * the cap, applied in a DEEP COPY of km.toml (``[ocr].figure_max_tokens``); km.toml is never
    written, and every call's ``max_tokens`` is asserted equal to the run's cap (VOID otherwise);
  * a :class:`CapMeter` around the live client that (i) bounds ADMITTED concurrency to ``k``
    (= ``resolve_fanout_width(["km-ocr"])``, the dispatcher's per-engine cap) with a semaphore, so
    the dispatcher queue stays empty and the ledger's ``latency_ms`` (which starts BEFORE
    ``/acquire``) is close to the forward time; (ii) tags every gateway-ledger record with the
    figure path (``gateway_ledger.request_unit``); (iii) records ``usage.completion_tokens`` (the
    client's thread-local ``last_usage``), ``finish_reason``/``stop_reason`` and the two runaway
    detectors the figure call does not otherwise see — ``km.ingest.normalize.detect_degenerate``
    and ``km.ingest.ocr_drift.detect`` over the RAW output;
  * a run-scoped gateway ledger directory (``KM_GATEWAY_LEDGER_DIR`` = ``<run-root>/local-only/
    ledger``), flushed after every run.

Serve identity: the FC-2 pins (``eval/packs/fc2/pins.json`` ``serve_identity``) are read at every
run's start and end with ``fc2_demo.identity_void`` (the library compare + ``engine``); a change
VOIDs and stops.

Outputs: ``<run-root>/local-only/figures.jsonl`` (per-figure rows incl. description and RAW model
output — corpus-derived, gitignored), ``<run-root>/local-only/ledger/`` and
``<run-root>/run_log.json`` (operational facts only). Readings are ``eval/tools/cap_score.py``'s.

Usage:
  setsid nohup python eval/tools/cap_demo.py --run-root DIR --llm live --pidfile DIR.pid \
      > DIR.out 2>&1 &
  python eval/tools/cap_demo.py --run-root DIR --llm live --rehearse   # synthetic, 1 call/arm
  python eval/tools/cap_demo.py --run-root DIR --llm stub  [...]        # dry run, no plane
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import signal
import sys
import threading
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fc2_demo as fc2  # noqa: E402 — the reused, tagged FC-2 instrument

REPO = fc2.REPO
PACK = REPO / "eval/packs/cap"
CAPS = {"c512": 512, "c1024": 1024, "c2048": 2048}
CONTROL = "c512"
#: PREREG §3: the pinned execution order (interleaved, two replicates per arm).
DEFAULT_RUNS = ("v2c512a", "v2c1024a", "v2c2048a", "v2c512b", "v2c1024b", "v2c2048b")
PURPOSE = "cap-demo"
#: PREREG §4 VOID 11: answered live calls allowed to lack ``usage.completion_tokens`` per run.
MAX_USAGE_MISSING = 2


class Void(fc2.Void):
    """A CAP PREREG VOID condition."""


def run_cap(run: str) -> tuple[str, int]:
    """``v2c1024a`` -> (``c1024``, 1024). Refuses any other shape."""
    if not run.startswith("v2c") or not run[-1].isalpha():
        raise ValueError(f"run {run!r} is not v2c<cap><replicate>")
    arm = run[2:-1]
    if arm not in CAPS:
        raise ValueError(f"run {run!r}: arm {arm!r} not in {sorted(CAPS)}")
    return arm, CAPS[arm]


def cap_config(toml: dict, cap: int) -> dict:
    """A DEEP COPY of km.toml with ``[ocr].figure_max_tokens`` = ``cap`` (km.toml untouched)."""
    cfg = copy.deepcopy(toml)
    cfg.setdefault("ocr", {})["figure_max_tokens"] = int(cap)
    return cfg


# ------------------------------------------------------------------------------ the meter
@dataclass
class CapMeter:
    """Bounds admitted concurrency to ``k``; records tokens, finish signals and runaway checks."""

    inner: Any
    k: int
    lock: threading.Lock = field(default_factory=threading.Lock)
    in_flight: int = 0
    max_in_flight: int = 0
    calls: int = 0
    per_path: dict[str, dict] = field(default_factory=dict)
    sem: threading.BoundedSemaphore = field(init=False)

    def __post_init__(self) -> None:
        self.sem = threading.BoundedSemaphore(max(1, self.k))

    @property
    def dispatch_url(self) -> Any:
        return getattr(self.inner, "dispatch_url", None)

    def ocr_page(self, image: Path, **kw: Any) -> Any:
        from km.common import gateway_ledger
        from km.ingest import ocr_drift
        from km.ingest.normalize import detect_degenerate

        key = f"pages/{Path(image).parent.name}/{Path(image).name}"
        with self.sem:
            with self.lock:
                self.in_flight += 1
                self.max_in_flight = max(self.max_in_flight, self.in_flight)
            try:
                with gateway_ledger.request_unit(key):
                    res = self.inner.ocr_page(image, **kw)
                usage = getattr(self.inner, "last_usage", None)  # thread-local: THIS call's
            except Exception as exc:
                # Fable r1 MINOR-2: a content-shaped refusal (image_rejected / image_unreadable)
                # is a production disposition the stage records and continues past — meter it as
                # a row (the cap check still holds) and re-raise; the stage decides what it is.
                with self.lock:
                    self.per_path[key] = {
                        "max_tokens": kw.get("max_tokens"),
                        "finish_reason": None,
                        "stop_reason": None,
                        "completion_tokens": None,
                        "prompt_tokens": None,
                        "raw_chars": 0,
                        "raw_degenerate": False,
                        "raw_drift": False,
                        "raw": "",
                        "error": type(exc).__name__,
                    }
                raise
            finally:
                with self.lock:
                    self.in_flight -= 1
                    self.calls += 1
        raw = getattr(res, "markdown", "") or ""
        try:
            drift = ocr_drift.detect(raw) is not None
        except Exception:  # noqa: BLE001 — the production caller treats a raise as "no drift"
            drift = False
        rec = {
            "max_tokens": kw.get("max_tokens"),
            "finish_reason": getattr(res, "finish_reason", None),
            "stop_reason": getattr(res, "stop_reason", None),
            "completion_tokens": (usage or {}).get("completion_tokens"),
            "prompt_tokens": (usage or {}).get("prompt_tokens"),
            "raw_chars": len(raw),
            "raw_degenerate": bool(detect_degenerate(raw)),
            "raw_drift": drift,
            "raw": raw,
            "error": None,
        }
        with self.lock:
            self.per_path[key] = rec
        return res


# ------------------------------------------------------------------------------ one run
def run_cap_one(
    *,
    run: str,
    rows: list[dict],
    toml: dict,
    llm: Any,
    frozen: Path,
    workdir: Path,
    k: int,
    pinned_targets: dict,
    max_usage_missing: int | None = None,
) -> tuple[list[dict], dict]:
    """One run at one cap through ``fc2_demo.run_one``. Raises :class:`Void`.

    ``max_usage_missing`` (live runs: :data:`MAX_USAGE_MISSING`): more answered calls than this
    with no ``usage.completion_tokens`` VOID the run (Fable r1 MINOR-3) — R5 must not silently
    read ``n 0``. Calls that raised (``error`` set) carry no usage by construction and are
    excluded.
    """
    arm, cap = run_cap(run)
    meter = CapMeter(llm, k)
    out, facts = fc2.run_one(
        run=run,
        rows=rows,
        cfg=cap_config(toml, cap),
        llm=meter,
        frozen=frozen,
        workdir=workdir,
        k=k,
        pinned_targets=pinned_targets,
    )
    bad = sorted(p for p, m in meter.per_path.items() if m["max_tokens"] != cap)
    if bad or len(meter.per_path) != len(rows):
        raise Void(
            f"{run}: cap not applied ({len(bad)} calls != {cap}) or metered "
            f"{len(meter.per_path)} != {len(rows)}"
        )
    missing = sum(
        1 for m in meter.per_path.values() if m["error"] is None and m["completion_tokens"] is None
    )
    if max_usage_missing is not None and missing > max_usage_missing:
        raise Void(f"{run}: usage.completion_tokens missing on {missing} answered calls")
    for r in out:
        m = meter.per_path[r["path"]]
        r.update({"cap_arm": arm, "cap": cap, **m})
    facts.update(
        {
            "cap_arm": arm,
            "cap": cap,
            "k_admitted": k,
            "max_admitted_in_flight": meter.max_in_flight,
            "client_outstanding_max_in_flight": facts.get("max_in_flight"),
            "n_usage_missing": missing,
            "n_call_errors": sum(1 for m in meter.per_path.values() if m["error"]),
        }
    )
    return out, facts


def set_ledger_dir(path: Path) -> Path:
    """Point the gateway ledger at a run-scoped directory; returns what the ledger resolves."""
    from km.common import gateway_ledger

    path.mkdir(parents=True, exist_ok=True)
    os.environ["KM_GATEWAY_LEDGER_DIR"] = str(path)
    os.environ.pop("KM_GATEWAY_LEDGER", None)  # never inherit a kill switch
    gateway_ledger.reset()
    return gateway_ledger.ledger_dir()


# ------------------------------------------------------------------------------ main
STOPPED = "stopped by SIGTERM"


def sigterm_handler(log: dict, root: Path, exit_fn: Any = os._exit) -> Any:
    """Fable r1 NIT-2: the PREREG's only legal stop writes a VOID run log, then exits at once.

    Python's default SIGTERM action skips ``finally``, so the stop would leave no log. Unwinding
    instead would wait for the stage's pool threads to finish their in-flight calls (minutes),
    and they would keep submitting figures meanwhile. So: mark VOID, write ``run_log.json``,
    flush the ledger, ``os._exit(3)`` (in-flight HTTP is abandoned; the gateway cancels on
    disconnect).
    """

    def _handle(signum: int, frame: Any) -> None:
        from km.common import gateway_ledger

        log["void"] = f"{log['void']} | {STOPPED}" if log.get("void") else STOPPED
        try:
            (root / "run_log.json").write_text(
                json.dumps(log, indent=1, sort_keys=True, default=str)
            )
            # Fable r2 MINOR-B: the main thread may itself hold the ledger lock (a flush after a
            # run); the production SIGTERM bound keeps the stop from deadlocking on it.
            gateway_ledger.flush(lock_timeout_s=gateway_ledger.SIGTERM_LOCK_TIMEOUT_S)
        finally:
            exit_fn(3)

    return _handle


def make_stub() -> Any:
    return fc2.StubLLM()


def make_live_client() -> Any:
    """The live client, bound to the model plane EXPORTED in this process (OI-959): both ``KM_LLM_BASE_URL`` and
    ``KM_DISPATCH_URL`` must be set in the process environment (``driver_plane_urls`` raises ``PlaneUrlsRefused``
    otherwise), never taken from the /etc/km/env fallback, where the ``dispatch_url`` guard below could never fire."""
    from km.common.config import driver_plane_urls, load_config
    from km.common.llm import LLMClient

    return LLMClient(driver_plane_urls().apply(load_config()), purpose=PURPOSE)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    ap.add_argument("--run-root", type=Path, required=True)
    ap.add_argument("--llm", choices=("live", "stub"), required=True)
    ap.add_argument("--frozen-root", type=Path, default=fc2.DEFAULT_FROZEN)
    ap.add_argument("--runs", default=",".join(DEFAULT_RUNS))
    ap.add_argument("--pidfile", type=Path)
    ap.add_argument("--rehearse", action="store_true")
    a = ap.parse_args(argv)
    if a.pidfile is not None:  # FIRST act: the live pid
        a.pidfile.parent.mkdir(parents=True, exist_ok=True)
        a.pidfile.write_text(f"{os.getpid()}\n")
    if a.llm == "live" and not a.rehearse and a.runs != ",".join(DEFAULT_RUNS):
        ap.error(f"a live demonstration runs the pinned order {','.join(DEFAULT_RUNS)} only")
    runs = [r.strip() for r in a.runs.split(",") if r.strip()]
    for r in runs:
        try:
            run_cap(r)
        except ValueError as exc:
            ap.error(str(exc))

    root: Path = a.run_root
    (root / "local-only").mkdir(parents=True, exist_ok=True)
    ledger = set_ledger_dir(root / "local-only" / "ledger")
    restore_db = fc2.guard_no_db()
    from km.common import gateway_ledger
    from km.evalx.adapters_live_retrieval import resolve_fanout_width
    from km.ingest import figure_stage as fs
    from km.ingest import langdetect as ld

    original_resolver = fs.FigureTargetResolver
    toml = tomllib.loads((REPO / "km.toml").read_text(encoding="utf-8"))
    toml_sha = fc2.sha_file(REPO / "km.toml")
    pins = json.loads(fc2.PINS.read_text())
    log: dict[str, Any] = {
        "schema": "cap-run-log/1",
        "mode": "rehearse" if a.rehearse else "run",
        "llm": a.llm,
        "purpose": PURPOSE,
        "km_toml_sha256": toml_sha,
        "km_toml_figure_max_tokens": (toml.get("ocr") or {}).get("figure_max_tokens"),
        "ledger_dir_resolved": str(ledger),
        "runs": [],
        "void": None,
    }
    previous_term = signal.signal(signal.SIGTERM, sigterm_handler(log, root))
    try:
        if Path(ledger) != root / "local-only" / "ledger":
            raise Void(f"gateway ledger resolves to {ledger}, not the run root")
        got = fc2.sha_file(REPO / fc2.ARMS["v2"])
        if got != pins["prompt_sha256"]["v2"]:
            raise Void(f"v2 prompt sha {got} != pinned {pins['prompt_sha256']['v2']}")
        if a.rehearse:
            rows, frozen = fc2.synthetic_rows(root / "local-only")
            pinned_targets = {rows[0]["image_path"]: "ru"}
            runs = ["v2c512r", "v2c1024r", "v2c2048r"]
        else:
            frozen = a.frozen_root
            got = fc2.frozen_manifest_sha(frozen)
            if got != pins["frozen_sample_manifest_sha256"]:
                raise Void(f"frozen tree sha {got} != pinned")
            rows = fc2.load_sample(frozen)
            pinned_targets = json.loads(fc2.PINNED_TARGETS.read_text())
        k, caps, mode = resolve_fanout_width([fc2.ALIAS], toml, None)
        log.update({"k": k, "caps": caps, "dispatcher_mode": mode, "sample_rows": len(rows)})
        if a.llm == "live":
            from km.common.config import PlaneUrlsRefused

            try:
                client: Any = make_live_client()
            except PlaneUrlsRefused as exc:
                raise Void(f"{exc}: the driver must self-admit via /acquire") from exc
            if not client.dispatch_url:
                raise Void("KM_DISPATCH_URL is not set: the driver must self-admit via /acquire")
            pinned_id = pins["serve_identity"]
        else:
            client = make_stub()
            pinned_id = None
        ld._get_model()  # lid.176 on the main thread before any pool starts
        fs.FigureTargetResolver = fc2._locked_resolver_cls()  # type: ignore[misc]

        all_rows: list[dict] = []
        for run in runs:
            start = fc2.read_identity() if a.llm == "live" else None
            if a.llm == "live":
                why = fc2.identity_void(pinned_id, start)
                if why:
                    raise Void(f"{run} start identity: {why}")
            t0 = time.time()
            r_rows, facts = run_cap_one(
                run=run,
                rows=rows,
                toml=toml,
                llm=client,
                frozen=frozen,
                workdir=root / "local-only" / "work" / run,
                k=k,
                pinned_targets=pinned_targets,
                max_usage_missing=MAX_USAGE_MISSING if a.llm == "live" else None,
            )
            t1 = time.time()
            gateway_ledger.flush()
            end = fc2.read_identity() if a.llm == "live" else None
            if a.llm == "live":
                why = fc2.identity_void(pinned_id, end)
                if why:
                    raise Void(f"{run} end identity: {why}")
            facts.update(
                {
                    "epoch_start": round(t0, 3),
                    "epoch_end": round(t1, 3),
                    "wall_s": round(t1 - t0, 1),
                    "identity_start": start,
                    "identity_end": end,
                }
            )
            log["runs"].append(facts)
            all_rows += r_rows
            print(
                f"[cap] {run}: calls {facts['calls']} cap {facts['cap']} k {k} "
                f"max_admitted_in_flight {facts['max_admitted_in_flight']} "
                f"client_outstanding_max {facts['client_outstanding_max_in_flight']} "
                f"wall {facts['wall_s']} s",
                flush=True,
            )
        sha = fc2.write_jsonl(root / "local-only" / "figures.jsonl", all_rows)
        log["local_only"] = {"figures.jsonl": sha, "rows": len(all_rows)}
        if a.rehearse:  # synthetic figure only: labels are safe to commit
            log["rehearsal"] = {
                r["run"]: {
                    "cap": r["cap"],
                    "dclass": r["dclass"],
                    "target": r["target"],
                    "finish_reason": r["finish_reason"],
                    "completion_tokens": r["completion_tokens"],
                    "raw_degenerate": r["raw_degenerate"],
                    "raw_drift": r["raw_drift"],
                    "dlang": ld.caption_language(r["description"], toml),
                }
                for r in all_rows
            }
    except fc2.Void as exc:
        log["void"] = str(exc)
        print(f"[cap] VOID: {exc}", file=sys.stderr, flush=True)
    except Exception as exc:  # noqa: BLE001 — a transport/admission failure the stage raised
        log["void"] = f"escaped {type(exc).__name__}: {exc}"
        print(f"[cap] VOID: {log['void']}", file=sys.stderr, flush=True)
    finally:
        signal.signal(signal.SIGTERM, previous_term)
        fs.FigureTargetResolver = original_resolver  # type: ignore[misc]
        restore_db()
        gateway_ledger.flush()
        if fc2.sha_file(REPO / "km.toml") != toml_sha:
            log["void"] = (log["void"] or "") + " | km.toml changed during the run"
        (root / "run_log.json").write_text(json.dumps(log, indent=1, sort_keys=True, default=str))
    return 0 if log["void"] is None else 3


if __name__ == "__main__":
    sys.exit(main())
