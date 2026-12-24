"""Shared runner plumbing: the environment contract, run-dir layout, run specs, progress (plan §3.2)."""

from __future__ import annotations

import atexit
import json
import os
import re
import sqlite3
import sys
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from kmeval import db

#: Environment keys the per-run subprocess must NEVER carry (DESIGN §3 runtime isolation; requirement 6).
FORBIDDEN_ENV = ("KM_DATABASE_URL", "KM_DISPATCH_URL")
#: Process-level overrides km would honour over the per-run km.toml; stripped from the subprocess env.
STRIPPED_ENV = (
    "KM_SYSTEM_PHASE",
    "KM_EXTRACT_ENDPOINT",
    "KM_WORKER_INSTANCE",
    "KM_LLM_BASE_URL",
    "KM_LLM_API_KEY",
    "KM_GATEWAY_LEDGER_DIR",
    "KM_GATEWAY_LEDGER",
    "KM_MODEL_MAP",
)
KM_ENV_FILE = Path("/etc/km/env")

EXIT_OK, EXIT_ERROR, EXIT_PAUSED, EXIT_CANCELLED = 0, 1, 3, 4


def env_path(name: str, default: str) -> Path:
    return Path(os.environ.get(name) or default)


def db_path() -> Path:
    return env_path("KMEVAL_DB", "/srv/kmeval/db/kmeval.sqlite")


def packs_dir() -> Path:
    return env_path("KMEVAL_PACKS", "/srv/kmeval/packs")


def runs_dir() -> Path:
    return env_path("KMEVAL_RUNS", "/srv/kmeval/runs")


def keys_dir() -> Path:
    return env_path("KMEVAL_KEYS", "/etc/kmeval/keys")


def snapshot_path() -> Path:
    return env_path("KMEVAL_SNAPSHOT", "/srv/kmeval/km.toml")


def pack_dir(pack_id: str) -> Path:
    """The installed pack whose MANIFEST ``pack_id`` is ``pack_id``: ``$KMEVAL_PACKS/<pack_id>`` when that
    is it,
    else the directory whose MANIFEST names it (the API looks packs up by MANIFEST id, not directory name)."""
    root = packs_dir()
    direct = root / pack_id
    if (direct / "MANIFEST.json").is_file():
        return direct
    for mf in sorted(root.glob("*/MANIFEST.json")):
        try:
            if json.loads(mf.read_text(encoding="utf-8")).get("pack_id") == pack_id:
                return mf.parent
        except (OSError, ValueError):
            continue
    raise FileNotFoundError(f"pack {pack_id!r} is not installed under {root}")


def run_dir(run_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", run_id):
        raise ValueError(f"unsafe run id {run_id!r}")
    return runs_dir() / run_id


def _pid_alive(pid: int) -> bool:
    """True when ``pid`` is a live kmeval runner process (its cmdline names ``kmeval.runner``), so a stale pid
    file whose pid was reused by an unrelated process does not block anything."""
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    return b"kmeval.runner" in cmd


def live_run_pids(rdir: Path) -> list[int]:
    """PIDs of the run's worker / scoring processes that are still alive (from ``<run dir>/*.pid``)."""
    out: list[int] = []
    if not rdir.is_dir():
        return out
    for pf in sorted(rdir.glob("*.pid")):
        try:
            pid = int(pf.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            continue
        if pid != os.getpid() and _pid_alive(pid):
            out.append(pid)
    return out


class PidFile:
    """``<run dir>/<name>.pid`` holding this process's pid for its life (removed on exit)."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def __enter__(self) -> PidFile:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(f"{os.getpid()}\n", encoding="utf-8")
        return self

    def __exit__(self, *exc: object) -> None:
        self.path.unlink(missing_ok=True)


def read_key(key_ref: str | None) -> str:
    """The candidate key from its key file (mode 600, readable only by the ``kmeval`` service user that both
    the API and the runner run as; never in the DB, never logged)."""
    if not key_ref:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", key_ref):
        raise ValueError(f"key_ref must be a plain file name, got {key_ref!r}")
    return (keys_dir() / key_ref).read_text(encoding="utf-8").strip()


@dataclass
class RunSpec:
    """Everything a worker needs about its run, written by the daemon to ``<run dir>/run.json``."""

    run_id: str
    candidate_base_url: str
    candidate_model: str
    candidate_root: str
    max_model_len: int | None
    key_ref: str | None
    concurrency: int
    item_width: int
    pack_ids: dict[str, str]
    km_toml: str
    #: TEST-ONLY calibration known-bad arm (T-CORRUPT deviation); None for every real run
    test_corruption: str | None = None
    #: OI-799: the reasoning profile each production alias gets under ``km_toml``
    #: (``kmeval.reasoning.record``:
    #: name + digest per alias, the profiles' fields). None only in a run.json written before OI-799.
    reasoning: dict[str, Any] | None = None

    def write(self, d: Path) -> Path:
        d.mkdir(parents=True, exist_ok=True)
        p = d / "run.json"
        p.write_text(json.dumps(asdict(self), indent=1, sort_keys=True) + "\n", encoding="utf-8")
        return p

    @classmethod
    def read(cls, d: Path) -> RunSpec:
        return cls(**json.loads((d / "run.json").read_text(encoding="utf-8")))


def update_progress(
    conn: sqlite3.Connection, run_id: str, suite: str, lock: threading.Lock | None = None, **fields: Any
) -> dict[str, Any]:
    """Merge ``fields`` into ``runs.progress[suite]`` atomically; returns the new progress JSON."""
    lk = lock or threading.Lock()
    with lk, db.tx(conn):
        row = conn.execute("SELECT progress FROM runs WHERE id=?", (run_id,)).fetchone()
        prog = json.loads(row["progress"]) if row and row["progress"] else {}
        entry = dict(prog.get(suite) or {})
        entry.update(fields)
        prog[suite] = entry
        conn.execute("UPDATE runs SET progress=? WHERE id=?", (db.dumps(prog), run_id))
    return prog


def read_progress(conn: sqlite3.Connection, run_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT progress FROM runs WHERE id=?", (run_id,)).fetchone()
    return json.loads(row["progress"]) if row and row["progress"] else {}


def run_status(conn: sqlite3.Connection, run_id: str) -> str:
    row = conn.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
    return str(row["status"]) if row else "missing"


#: Statuses of a run whose candidate calls may be in flight: they hold the run's serve key.
SERVE_HOLDING = ("running", "scoring")
_DEFAULT_PORT = {"http": 80, "https": 443}


def serve_key(endpoint_url: str, model: str) -> tuple[str, str]:
    """``(host:port, model)``: two runs with the same key would compete for the same inference serve, so
    they run one after the other; any other pair runs in parallel (owner, session 140). The host is
    case-folded, a missing port is the scheme's default, and the URL path is ignored."""
    u = urlsplit(endpoint_url.strip())
    scheme = (u.scheme or "http").lower()
    try:
        port = u.port
    except ValueError:
        port = None
    port = port or _DEFAULT_PORT.get(scheme)
    return f"{(u.hostname or '').lower()}:{port}", model.strip()


def blocking_run(conn: sqlite3.Connection, run_id: str) -> sqlite3.Row | None:
    """The run a QUEUED run waits for: the oldest other run with the same serve key that is running /
    scoring, or queued before it (first in, first out per key). None when nothing holds its key."""
    me = conn.execute(
        "SELECT id, created_at, endpoint_url, candidate_model FROM runs WHERE id=?", (run_id,)
    ).fetchone()
    if me is None:
        return None
    key = serve_key(me["endpoint_url"], me["candidate_model"])
    rows = conn.execute(
        "SELECT id, status, created_at, model_name, name, endpoint_url, candidate_model FROM runs"
        " WHERE id != ? AND status IN ('queued','running','scoring') ORDER BY created_at, id",
        (run_id,),
    ).fetchall()
    for r in rows:
        if serve_key(r["endpoint_url"], r["candidate_model"]) != key:
            continue
        if r["status"] in SERVE_HOLDING or (r["created_at"], r["id"]) < (me["created_at"], me["id"]):
            return r
    return None


def trace_files(run_directory: Path, name: str) -> None:
    """With ``KMEVAL_TRACE_ROOT`` set (:mod:`kmeval.fingerprint` only): at exit, write the files under that
    root which this process imported or opened to ``<run dir>/<name>.files.json``."""
    root = os.environ.get("KMEVAL_TRACE_ROOT")
    if not root:
        return
    opened: set[str] = set()

    def hook(event: str, args: tuple[Any, ...]) -> None:
        if event == "open" and isinstance(args[0], str) and args[0].startswith(root):
            opened.add(args[0])

    def write() -> None:
        modules = {f for m in list(sys.modules.values()) if (f := getattr(m, "__file__", None))}
        real = {os.path.realpath(f) for f in (*modules, *opened) if "__pycache__" not in f}
        under = sorted(os.path.relpath(f, root) for f in real if f.startswith(root + os.sep))
        (run_directory / f"{name}.files.json").write_text(json.dumps(under), encoding="utf-8")

    sys.addaudithook(hook)
    atexit.register(write)
