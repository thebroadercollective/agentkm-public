"""Shared guards for the d3 capture tools: local-only outputs, a read-only engine, canonical JSONL, digests."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any


class CaptureRefused(RuntimeError):
    """A precondition of a capture does not hold; nothing was written."""


def require_local_only(path: Path, what: str) -> Path:
    """A text-bearing output must sit under a ``local-only/`` directory (LANE.09; gitignored)."""
    p = Path(path).resolve()
    if "local-only" not in p.parts:
        raise CaptureRefused(
            f"{what} {p} carries corpus text: write it under a local-only/ directory"
        )
    return p


def dsn_database(dsn: str) -> str:
    """The database name of a DSN (``postgresql://u@h/db?x`` -> ``db``); '' when none."""
    tail = dsn.rstrip("/").rsplit("/", 1)[-1] if "/" in dsn else ""
    return tail.split("?", 1)[0]


def canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> int:
    n = 0
    with Path(path).open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(canonical(r) + "\n")
            n += 1
    return n


def read_only_engine(dsn: str | None = None):
    """An engine whose EVERY connection is a READ ONLY session (``SET SESSION CHARACTERISTICS``, issued on connect
    in SQL — never PGOPTIONS, MIG.12). A write through it fails in Postgres. Callers still assert it per
    transaction with :func:`assert_read_only`."""
    from sqlalchemy import create_engine, event

    url = dsn if dsn is not None else os.environ.get("KM_DATABASE_URL", "")
    if not url:
        raise CaptureRefused(
            "KM_DATABASE_URL is unset (MIG.13: it would fall back to production silently)"
        )
    if "+psycopg" not in url:
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    eng = create_engine(url, pool_pre_ping=True, pool_size=16, max_overflow=4)

    @event.listens_for(eng, "connect")
    def _ro(dbapi_conn, _rec):  # pragma: no cover - live wiring
        cur = dbapi_conn.cursor()
        cur.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        cur.execute("SET statement_timeout = '300s'")
        cur.close()
        dbapi_conn.commit()

    return eng


def assert_read_only(conn, expect_db: str) -> None:
    """The transaction is read-only and on ``expect_db`` (the database NAME, MIG.13), or refuse."""
    from sqlalchemy import text

    db, ro = conn.execute(
        text("SELECT current_database(), current_setting('transaction_read_only')")
    ).one()
    if ro != "on":
        raise CaptureRefused(f"transaction not read-only on {db!r} ({ro!r})")
    if db != expect_db:
        raise CaptureRefused(f"current_database() {db!r} != --expect-db {expect_db!r}")
