"""L1-capture test harness: a throwaway kmeval store (DB, packs, keys, runs, snapshot) in a tmp
dir, and helpers to
queue a run and drive it through the REAL daemon -> fresh worker subprocess path."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from kmeval import db, kmpin
from kmeval.runner import daemon

MODELEVAL = Path(__file__).resolve().parents[1]
#: The km tree under test: this checkout on the dev box, the pinned tree on the eval box (KMEVAL_KM_ROOT).
REPO = Path(os.environ.get("KMEVAL_KM_ROOT") or MODELEVAL.parent)
PACKS = Path(__file__).resolve().parent / "packs"


class Store:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.db = tmp / "db" / "kmeval.db"
        self.packs = tmp / "packs"
        self.runs = tmp / "runs"
        self.keys = tmp / "keys"
        self.snapshot = tmp / "km.toml"
        for d in (self.db.parent, self.packs, self.runs, self.keys):
            d.mkdir(parents=True, exist_ok=True)
        for name in ("extract-trivial", "generate-trivial", "adjudication-trivial"):
            shutil.copytree(PACKS / name, self.packs / name)
        (self.keys / "cand.key").write_text("sk-cand-test\n", encoding="utf-8")
        snap = kmpin.snapshot_toml(
            (REPO / "km.toml").read_text(encoding="utf-8"),
            km_root=REPO,
            store_root=str(tmp / "store"),
        )
        self.snapshot.write_text(snap.text, encoding="utf-8")
        self.conn = db.connect(self.db)

    def env(self) -> dict[str, str]:
        return {
            "KMEVAL_DB": str(self.db),
            "KMEVAL_PACKS": str(self.packs),
            "KMEVAL_RUNS": str(self.runs),
            "KMEVAL_KEYS": str(self.keys),
            "KMEVAL_SNAPSHOT": str(self.snapshot),
            "KMEVAL_ALLOW_KM_ENV_FILE": "1",
            "PYTHONPATH": f"{MODELEVAL}{os.pathsep}{REPO / 'src'}",
            "KMEVAL_PYTHON": os.environ.get("KMEVAL_PYTHON") or sys.executable,
        }

    def queue(
        self,
        run_id: str,
        base_url: str,
        suites: list[str],
        *,
        model: str = "cand",
        concurrency: int = 8,
        preflight: dict[str, Any] | None = None,
    ) -> None:
        with db.tx(self.conn):
            self.conn.execute(
                "INSERT INTO runs (id, created_at, status, model_name, quantization, endpoint_url,"
                " candidate_model,"
                " key_ref, suites, pack_ids, km_sha, concurrency, preflight)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    db.now(),
                    "queued",
                    "Fake candidate",
                    "fp8",
                    base_url,
                    model,
                    "cand.key",
                    json.dumps(suites),
                    json.dumps({s: f"{s}-trivial" for s in suites}),
                    "worktree",
                    concurrency,
                    json.dumps(preflight) if preflight else None,
                ),
            )

    def drive(self, run_id: str, *, score: bool = False, env: dict[str, str] | None = None) -> str:
        """Drive the run through the REAL daemon. ``score=False`` (the default: these suites' own tests
        score in-process) stops after generation; ``score=True`` also runs the scoring subprocesses."""
        old = dict(os.environ)
        os.environ.update(self.env())
        os.environ.update(env or {})
        try:
            return daemon.drive_run(self.conn, run_id, poll_s=0.1, score=score)
        finally:
            os.environ.clear()
            os.environ.update(old)

    def calls(
        self, run_id: str, suite: str | None = None, *, superseded: int | None = 0
    ) -> list[dict[str, Any]]:
        q = "SELECT * FROM calls WHERE run_id=?"
        args: list[Any] = [run_id]
        if suite:
            q += " AND suite=?"
            args.append(suite)
        if superseded is not None:
            q += " AND superseded=?"
            args.append(superseded)
        return [dict(r) for r in self.conn.execute(q + " ORDER BY item_id, seq", args)]

    def outputs(self, run_id: str, suite: str) -> dict[str, Any]:
        return {
            r["item_id"]: (r["status"], json.loads(r["output"]) if r["output"] else r["error"])
            for r in self.conn.execute(
                "SELECT item_id, status, output, error FROM item_status WHERE run_id=? AND suite=?",
                (run_id, suite),
            )
        }
