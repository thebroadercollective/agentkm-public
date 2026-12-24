"""Plumbing shared by the LINKPERF instruments: where text may be written, which database may be read or written, JSONL."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, text

#: Databases the read-only instruments refuse outright: production and every personal store (the brief: no corpus text
#: is read off the working store by these tools; a copy is).
REFUSED_READ = ("km", "km_personal", "km_e2e")


class Refused(RuntimeError):
    """An instrument refused to run where it was pointed."""


def local_only(path: str | Path) -> Path:
    """``path`` resolved; refused unless one of its directories is named ``local-only`` (LANE.09: text-bearing outputs)."""
    p = Path(path).resolve()
    if "local-only" not in p.parts:
        raise Refused(f"text-bearing output must sit under a local-only/ directory: {p}")
    return p


def database(conn: Connection) -> str:
    return str(conn.execute(text("SELECT current_database()")).scalar_one())


def readable_copy(conn: Connection) -> str:
    """The database's name, refused for production and personal stores (a copy is read, never the working store)."""
    name = database(conn)
    if name in REFUSED_READ or name.endswith("_personal") or name.endswith("_pers"):
        raise Refused(f"refusing to read pack text from {name!r}: point the instrument at a copy")
    return name


def read_only(conn: Connection, *, timeout_ms: int = 60000) -> None:
    """The guards of an ad-hoc read (MIG.06, MIG.12): one READ ONLY transaction with a statement timeout."""
    conn.execute(text("SET TRANSACTION READ ONLY"))
    conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout_ms)}"))


def write_jsonl(path: Path, rows: Iterable[Any]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True, default=str) + "\n")
            n += 1
    return n


def read_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True, default=str) + "\n"
    )
