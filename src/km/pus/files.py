"""The personal file tree (PUS-T2.5; CONTRACTS.md section 1.4; DESIGN section 1.8 and section 6.2).

Layout: ``<[personal].root>/<the 32 hexadecimal characters of the store id>/{raw,derived}/...`` with the CORPUS layout
below each (raw: ``<sha[0:2]>/<sha>.<ext>``). The directory name comes ONLY from ``km.pus.store_id.store_dir`` (the
``u:`` prefix is dropped, so no path component holds a colon), and nothing here spells the root: it is the
configuration's (``km.pus.settings``).

* :func:`store_paths` -- the store's own tree; :func:`store_config` -- a copy of the process configuration whose
  ``paths.raw`` / ``paths.derived`` point into it, which a personal worker hands to every job of that store, so a
  handler that writes under ``ctx.raw_dir`` / ``ctx.derived_dir`` or reads ``config.paths`` lands in the store's tree;
* :func:`sweep_orphans` -- the in-store orphan sweep: a raw file whose sha256 has no document row of THAT store is
  removed (crash safety: the database first, the files second, so a file can outlive its row, never the reverse).
  An upload writes its raw file BEFORE its row commits, under ``pg_advisory_xact_lock(hashtext(<sha>))``
  (``km.ingest.intake``), so the sweep takes that lock without waiting before it removes a candidate and reads the
  row again under it (fold r1, F5): a file of an upload still in its transaction is never removed.
  **Not wired yet:** no process calls the sweep. When and by whom it runs (the purge/orphan phase, DESIGN P6) is
  lane E-DEL's or the pus-2 owner's; see the lane report's open points.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from pathlib import Path

from sqlalchemy import Connection, text

from km.common.config import Config
from km.pus import store_id as sid

log = logging.getLogger(__name__)

_RAW_NAME = re.compile(r"(?P<sha>[0-9a-f]{64})\.[a-z0-9]+")


@dataclass(frozen=True)
class StorePaths:
    root: Path
    raw: Path
    derived: Path


def store_paths(root: Path, store: str) -> StorePaths:
    """The store's tree under ``root``. Raises ``ValueError`` on anything that is not a store id."""
    base = Path(root) / sid.store_dir(store)
    return StorePaths(root=base, raw=base / "raw", derived=base / "derived")


def store_config(config: Config, root: Path, store: str) -> Config:
    """``config`` with ``paths.raw`` and ``paths.derived`` pointing into the store's tree (everything else kept)."""
    p = store_paths(root, store)
    return replace(config, paths={**config.paths, "raw": str(p.raw), "derived": str(p.derived)})


def scoped_store(conn: Connection) -> str:
    """The store of the caller's scoped transaction (``km.current_store()``: it refuses an unset or malformed
    scope with SQLSTATE 42501). Used by intake to put a personal file under its own store's tree."""
    store = conn.execute(text("SELECT km.current_store()")).scalar_one()
    if not sid.is_store_id(store):  # the SQL side checks the grammar too; this is the Python twin
        raise ValueError("not a personal store id")
    return store


_LIVE_SHAS_SQL = text("SELECT sha256 FROM km.documents WHERE store_id = km.current_store()")
#: the lock intake holds from before its raw write until its commit (km.ingest.intake, "Serialize same-content
#: races"), taken WITHOUT waiting: held by an open upload -> the file is in use, left for a later pass
_TRY_CONTENT_LOCK_SQL = text("SELECT pg_try_advisory_xact_lock(hashtext(:sha))")
_HAS_ROW_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM km.documents WHERE store_id = km.current_store() AND sha256 = :sha)"
)


def sweep_orphans(conn: Connection, root: Path, store: str) -> list[Path]:
    """Remove every raw file of ``store`` whose sha256 has no document row of that store. ``conn`` is a
    transaction scoped to ``store`` (row-level security makes the read the store's own); it keeps the content locks
    it took until it ends. Returns what was removed; a file whose name is not ``<sha>.<ext>`` is left alone and
    logged by count only, and so is a file whose content lock an upload holds (counted as busy)."""
    if scoped_store(conn) != store:
        raise ValueError("the connection is scoped to another store")
    raw = store_paths(root, store).raw
    if not raw.is_dir():
        return []
    live = {r[0] for r in conn.execute(_LIVE_SHAS_SQL)}
    removed: list[Path] = []
    foreign = busy = 0
    for f in sorted(raw.glob("*/*")):
        m = _RAW_NAME.fullmatch(f.name)
        if not f.is_file() or m is None or f.parent.name != m["sha"][:2]:
            foreign += 1
            continue
        sha = m["sha"]
        if sha in live:
            continue
        if not conn.execute(_TRY_CONTENT_LOCK_SQL, {"sha": sha}).scalar():
            busy += 1  # an upload of this content is in its transaction: never remove its file
            continue
        if conn.execute(_HAS_ROW_SQL, {"sha": sha}).scalar():
            continue  # its row committed after the first read
        f.unlink(missing_ok=True)
        removed.append(f)
    if removed or foreign or busy:
        # counts only: a personal path or name never reaches a log
        log.info(
            "personal orphan sweep: removed=%d unrecognised=%d busy=%d",
            len(removed),
            foreign,
            busy,
        )
    return removed


__all__ = ["StorePaths", "scoped_store", "store_config", "store_paths", "sweep_orphans"]
